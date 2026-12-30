#!/usr/bin/env python3
from __future__ import annotations

import argparse
import copy
import hashlib
import importlib.util
import json
import os
import re
import subprocess
import sys
import tempfile
import time
import tomllib
from datetime import datetime, timedelta
from contextvars import ContextVar
from functools import wraps
from pathlib import Path
from typing import Any, Iterable
from zoneinfo import ZoneInfo

try:  # Windows
    import msvcrt
except ImportError:  # pragma: no cover
    msvcrt = None

try:  # POSIX test environments
    import fcntl
except ImportError:  # pragma: no cover
    fcntl = None


SCHEMA_VERSION = 1
USAGE_AUDIT_VERSION = "skill-usage-audit-v7"
SUPPORTED_USAGE_AUDIT_VERSIONS = {USAGE_AUDIT_VERSION}
USAGE_SEMANTICS_VERSION = 7
DEFAULT_USAGE_TIMEZONE = "Asia/Shanghai"
# Keep equal to the hour the weekly automation runs, so its window has fully elapsed.
DEFAULT_USAGE_BOUNDARY_HOUR = 10
UNSEEN_STREAK_THRESHOLD = 4
ROUTINE_QUEUE_LIMIT = 3
MAX_DECISION_SUMMARY = 600
MAX_COMMAND_DETAIL = 1200
LOCK_TIMEOUT_SECONDS = 5.0
GIT_COMMAND_TIMEOUT_SECONDS = 30.0
SHA40_PATTERN = re.compile(r"^[0-9a-f]{40}$")
NULL_FINGERPRINT_VALUES = {"", "none", "null"}
ATOMIC_REPLACE_DELAYS = (0.0, 0.05, 0.1, 0.2, 0.4)

PENDING_STATUSES = {
    "queued",
    "awaiting_decision",
    "facts",
    "revising",
    "retry_pending",
}
ACTIVE_BATCH_STATUSES = {"awaiting_confirmation", "ready"}
INVALIDATABLE_BATCH_STATUSES = {
    *ACTIVE_BATCH_STATUSES,
    "partial_failed",
    "partial_blocked",
    "blocked",
}
TERMINAL_FINDING_STATUSES = {
    "archived",
    "closed",
    "completed",
    "execution_declined",
    "historical",
    "rejected",
    "resolved",
    "waiting_evidence",
}
HISTORICAL_FINDING_STATUSES = {"archived", "historical"}
BENIGN_UPSTREAM_STATUSES = {
    "already_reviewed",
    "no_relevant_change",
    "provenance_only",
    "up_to_date",
}
MISSED_USE_ALERT_WEEKS = 2

if __name__ == "__main__":
    sys.dont_write_bytecode = True

SCRIPT_PATH = Path(__file__).resolve()
_discovery_spec = importlib.util.spec_from_file_location("weekly_discovery", SCRIPT_PATH.with_name("weekly_discovery.py"))
DISCOVERY = importlib.util.module_from_spec(_discovery_spec)
_discovery_spec.loader.exec_module(DISCOVERY)
SKILL_ROOT = SCRIPT_PATH.parent.parent
DEFAULT_SKILLS_ROOT = SKILL_ROOT.parent
DEFAULT_AGENTS_ROOT = DEFAULT_SKILLS_ROOT.parent
DEFAULT_REPORTS_ROOT = DEFAULT_AGENTS_ROOT / "reports" / "skill-upstream"
DEFAULT_STATE_PATH = DEFAULT_REPORTS_ROOT / "weekly-review-state.json"
DEFAULT_DASHBOARD_ROOT = DEFAULT_REPORTS_ROOT / "usage" / "dashboard"
DEFAULT_DASHBOARD_TEMPLATE = SKILL_ROOT / "assets" / "skill-usage-dashboard.html"
DEFAULT_SYNC_HELPER = (
    DEFAULT_AGENTS_ROOT
    / "automation"
    / "ccswitch-skill-sync"
    / "Invoke-CcSwitchSkillSync.ps1"
)


class StateError(RuntimeError):
    pass


class LockConflict(StateError):
    pass


def now_iso() -> str:
    return datetime.now(ZoneInfo("Asia/Shanghai")).isoformat(timespec="seconds")


def today_local() -> str:
    return datetime.now(ZoneInfo("Asia/Shanghai")).date().isoformat()


def usage_window_for_date(
    date: str,
    *,
    timezone_name: str = DEFAULT_USAGE_TIMEZONE,
    explicit_end: str | None = None,
) -> tuple[str, str]:
    timezone = ZoneInfo(timezone_name)
    if explicit_end:
        normalized = explicit_end.strip().replace("Z", "+00:00")
        end = datetime.fromisoformat(normalized)
        if end.tzinfo is None:
            end = end.replace(tzinfo=timezone)
        else:
            end = end.astimezone(timezone)
    else:
        end = datetime.fromisoformat(f"{date}T{DEFAULT_USAGE_BOUNDARY_HOUR:02d}:00:00").replace(
            tzinfo=timezone
        )
        end -= timedelta(days=(end.weekday() - 5) % 7)
    start = end - timedelta(days=7)
    return start.isoformat(), end.isoformat()


def compact_text(value: Any, limit: int = MAX_DECISION_SUMMARY) -> str:
    text = re.sub(r"\s+", " ", str(value or "")).strip()
    if len(text) <= limit:
        return text
    return text[: max(0, limit - 3)].rstrip() + "..."


def canonical_json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), sort_keys=True)


def fingerprint(value: Any) -> str:
    return hashlib.sha256(canonical_json(value).encode("utf-8")).hexdigest()


def file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def stable_slug(value: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", value.lower()).strip("-")
    return slug[:48] or "item"


def stable_finding_id(kind: str, subject: str, purpose: str) -> str:
    suffix = fingerprint([kind, subject, purpose])[:12]
    return f"{stable_slug(kind)}:{stable_slug(subject)}:{suffix}"


def normalize_targets(values: Iterable[str]) -> list[str]:
    result: list[str] = []
    for raw in values:
        raw_value = str(raw or "").replace("\\", "/").strip()
        if (
            not raw_value
            or raw_value.startswith("/")
            or re.match(r"^[a-zA-Z]:", raw_value)
        ):
            continue
        value = raw_value.strip(" /")
        if not value or value.startswith(".") or ".." in Path(value).parts:
            continue
        if value not in result:
            result.append(value)
    return result


def target_skill_name(path_value: str) -> str:
    normalized = str(path_value or "").replace("\\", "/").strip("/")
    return normalized.split("/", 1)[0] if normalized else ""


def tree_fingerprint(path: Path) -> str:
    if not path.exists():
        return fingerprint({"status": "missing", "path": path.name})
    if path.is_file():
        return fingerprint({"type": "file", "name": path.name, "sha256": file_sha256(path)})
    rows: list[dict[str, str]] = []
    for child in sorted(path.rglob("*"), key=lambda item: item.as_posix().lower()):
        if not child.is_file():
            continue
        relative = child.relative_to(path)
        if any(part in {".git", "__pycache__"} for part in relative.parts):
            continue
        try:
            child_fingerprint = file_sha256(child)
        except OSError as exc:
            child_fingerprint = f"read-error:{exc.__class__.__name__}"
        rows.append({"path": relative.as_posix(), "sha256": child_fingerprint})
    return fingerprint(rows)


# A scan is one observation snapshot. Reuse its tree hashes only while building
# that snapshot; approvals, execution checks and later scans must hash afresh.
_SCAN_TREE_CACHE: ContextVar[dict[str, str] | None] = ContextVar("weekly_scan_tree_cache", default=None)


def with_scan_tree_cache(function):
    @wraps(function)
    def scoped(*args, **kwargs):
        token = _SCAN_TREE_CACHE.set({})
        try:
            return function(*args, **kwargs)
        finally:
            _SCAN_TREE_CACHE.reset(token)
    return scoped


def source_fingerprint(skills_root: Path, targets: Iterable[str]) -> str:
    normalized = normalize_targets(targets)
    rows = []
    for target in normalized:
        candidate = (skills_root / target).resolve()
        try:
            candidate.relative_to(skills_root.resolve())
        except ValueError:
            rows.append({"target": target, "fingerprint": "outside-skills-root"})
            continue
        cache = _SCAN_TREE_CACHE.get()
        key = str(candidate)
        if cache is None:
            tree_value = tree_fingerprint(candidate)
        else:
            if key not in cache:
                cache[key] = tree_fingerprint(candidate)
            tree_value = cache[key]
        rows.append({"target": target, "fingerprint": tree_value})
    return fingerprint(rows)


def outside_root_targets(skills_root: Path, targets: Iterable[str]) -> list[str]:
    root = skills_root.resolve()
    outside = []
    for target in normalize_targets(targets):
        try:
            (root / target).resolve().relative_to(root)
        except (OSError, ValueError):
            outside.append(target)
    return outside


def run_retry_git(
    repository: Path, *arguments: str
) -> tuple[subprocess.CompletedProcess[str] | None, str | None]:
    try:
        completed = subprocess.run(
            ["git", "-C", str(repository), *arguments],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,
            timeout=GIT_COMMAND_TIMEOUT_SECONDS,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        return None, compact_text(f"git command failed: {exc}")
    return completed, None


def verified_retry_source_fingerprint(
    skills_root: Path, finding: dict[str, Any]
) -> tuple[str | None, str | None]:
    proposed = finding.get("proposal") or {}
    targets = normalize_targets(proposed.get("targets", []))
    if not targets:
        return None, "retry proposal has no valid source targets"
    outside = outside_root_targets(skills_root, targets)
    if outside:
        return None, f"retry targets resolve outside the skills root: {', '.join(outside)}"

    current = source_fingerprint(skills_root, targets)
    if current == finding.get("source_fingerprint"):
        return current, None

    execution = finding.get("execution") or {}
    execution_commit = str(execution.get("commit") or "").lower()
    remote_sha = str(execution.get("remote_sha") or "").lower()
    if execution.get("outcome") != "failed":
        return None, "retry source changed without a failed execution record"
    if not SHA40_PATTERN.fullmatch(execution_commit):
        return None, "failed execution does not record a full source commit"
    if not SHA40_PATTERN.fullmatch(remote_sha):
        return None, "failed execution does not record a full pushed remote SHA"

    top_level, error = run_retry_git(skills_root, "rev-parse", "--show-toplevel")
    if error or top_level is None or top_level.returncode != 0:
        return None, error or "unable to resolve the skills Git root"
    try:
        resolved_top_level = Path(top_level.stdout.strip()).resolve()
    except OSError as exc:
        return None, compact_text(f"unable to resolve the skills Git root: {exc}")
    if resolved_top_level != skills_root.resolve():
        return None, "retry source is not the authoritative skills Git root"

    head_result, error = run_retry_git(skills_root, "rev-parse", "HEAD")
    if error or head_result is None or head_result.returncode != 0:
        return None, error or "unable to resolve the current skills HEAD"
    head = head_result.stdout.strip().lower()
    if not SHA40_PATTERN.fullmatch(head):
        return None, "current skills HEAD is not a full commit SHA"

    for commit in (execution_commit, remote_sha):
        exists, error = run_retry_git(skills_root, "cat-file", "-e", f"{commit}^{{commit}}")
        if error or exists is None or exists.returncode != 0:
            return None, error or f"recorded retry commit is unavailable: {commit}"

    for ancestor, descendant, label in (
        (execution_commit, remote_sha, "source commit is not contained in the recorded remote SHA"),
        (remote_sha, head, "recorded remote SHA is not an ancestor of current HEAD"),
    ):
        ancestry, error = run_retry_git(
            skills_root, "merge-base", "--is-ancestor", ancestor, descendant
        )
        if error or ancestry is None:
            return None, error or label
        if ancestry.returncode == 1:
            return None, label
        if ancestry.returncode != 0:
            return None, f"unable to verify retry commit ancestry: {label}"

    changed, error = run_retry_git(
        skills_root,
        "diff-tree",
        "--root",
        "--no-commit-id",
        "--name-only",
        "-r",
        execution_commit,
        "--",
        *targets,
    )
    if error or changed is None or changed.returncode != 0:
        return None, error or "unable to inspect the failed execution commit"
    changed_paths = [
        line.strip().replace("\\", "/")
        for line in changed.stdout.splitlines()
        if line.strip()
    ]
    for target in targets:
        prefix = target.rstrip("/") + "/"
        if not any(path == target or path.startswith(prefix) for path in changed_paths):
            return None, f"failed execution commit did not change retry target: {target}"

    dirty, error = run_retry_git(
        skills_root, "status", "--porcelain=v1", "--untracked-files=all", "--", *targets
    )
    if error or dirty is None or dirty.returncode != 0:
        return None, error or "unable to inspect retry target cleanliness"
    if dirty.stdout.strip():
        return None, "retry targets contain uncommitted or untracked changes"

    unchanged, error = run_retry_git(
        skills_root, "diff", "--quiet", execution_commit, head, "--", *targets
    )
    if error or unchanged is None:
        return None, error or "unable to compare retry targets with the failed execution commit"
    if unchanged.returncode == 1:
        return None, "retry targets changed after the failed execution commit"
    if unchanged.returncode != 0:
        return None, "unable to compare retry targets with the failed execution commit"
    return current, None


def relative_report_ref(path: Path, reports_root: Path) -> str:
    try:
        return path.resolve().relative_to(reports_root.resolve()).as_posix()
    except ValueError:
        return path.name


def atomic_write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary_name = tempfile.mkstemp(
        prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent)
    )
    temporary_path = Path(temporary_name)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        replace_error: OSError | None = None
        for delay in ATOMIC_REPLACE_DELAYS:
            if delay:
                time.sleep(delay)
            try:
                os.replace(temporary_path, path)
                replace_error = None
                break
            except OSError as exc:
                replace_error = exc
        if replace_error is not None:
            raise replace_error
    finally:
        if temporary_path.exists():
            temporary_path.unlink()


def atomic_write_json(path: Path, payload: Any) -> None:
    atomic_write_text(path, json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n")


def report_freshness(payload: Any, *, date: str, reused: bool) -> dict[str, Any]:
    """Describe report age independently of scan completeness or publication."""
    payload = payload if isinstance(payload, dict) else {}
    stamp = payload.get("generated_at")
    status = "unknown"
    age_seconds = None
    try:
        generated = datetime.fromisoformat(str(stamp).replace("Z", "+00:00"))
        if generated.tzinfo is not None:
            age_seconds = (datetime.now(generated.tzinfo) - generated).total_seconds()
            report_day = generated.astimezone(ZoneInfo(DEFAULT_USAGE_TIMEZONE)).date().isoformat()
            status = "report_day" if report_day == date else "older" if report_day < date else "later"
    except (ValueError, TypeError):
        pass
    return {"status": status, "generated_at": stamp, "age_seconds": age_seconds,
            "requested_date": date, "report_date": payload.get("date"), "reused": reused}


def audit_components(validation: dict[str, Any], *, usage_complete: bool,
                     usage_reasons: list[str]) -> dict[str, Any]:
    components = {}
    for audit, result in validation.items():
        reasons = [] if result["valid"] else [result.get("error") or "invalid report"]
        reasons.extend(result.get("check_reasons", []))
        if audit == "usage":
            reasons.extend(usage_reasons)
        complete = bool(result["valid"] and result.get("checks_complete", True)
                        and (audit != "usage" or usage_complete))
        components[audit] = {"complete": complete, "reasons": reasons,
                             "report_ref": result.get("report_ref"),
                             "freshness": result.get("freshness", {"status": "unknown"})}
    return components


def publication_status(state: dict[str, Any], report_paths: Iterable[Path] = ()) -> dict[str, Any]:
    """Read recorded execution/optional external report receipts; never publish."""
    items = []
    for finding in state.get("findings", {}).values():
        execution = finding.get("execution") or {}
        requires_sync = (finding.get("proposal") or {}).get("requires_runtime_sync", True)
        if not requires_sync:
            continue
        if not execution and finding.get("status") not in {"approved", "execution_pending", "retry_pending"}:
            continue
        outcome = execution.get("outcome")
        verified = (outcome == "success" and execution.get("sync_status") == "verified"
                    and bool(SHA40_PATTERN.fullmatch(str(execution.get("remote_sha") or ""))))
        status = "verified" if verified else outcome if outcome in {"failed", "blocked"} else "unknown"
        current = next((row for row in reversed(finding.get("successor_reconciliations", []))
                        if row.get("kind") == "current_state"
                        and row.get("status") == "superseded_current_verified"
                        and row.get("original_execution_fingerprint") == fingerprint(execution)), None)
        if current:
            items.append({"finding_id": finding["id"], "status": "verified", "known": True,
                          "source": "current_state_reconciliation",
                          "recorded_at": current["recorded_at"], "original_execution_status": status,
                          "original_history_proven": False,
                          "reasons": ["Current release and four layers independently verified; original execution retained as history."]})
            continue
        items.append({"finding_id": finding["id"], "status": status,
                      "known": status != "unknown", "source": "execution",
                      "recorded_at": execution.get("recorded_at"),
                      "reasons": [compact_text(execution.get("details"))] if execution.get("details") else []})
    for path in report_paths:
        report, error = load_json_file(path)
        # Existing final-status receipts keep source/runtime blockers under
        # unfinished. A completed isolated test is deliberately not publication.
        if error or not isinstance(report, dict) or not isinstance(report.get("unfinished"), list):
            items.append({"status": "unknown", "known": False, "source": "report",
                          "reasons": [error or "unsupported publication report"]})
            continue
        matched = False
        for row in report["unfinished"]:
            if not isinstance(row, dict) or "publication" not in str(row.get("object", "")).lower():
                continue
            matched = True
            blocked = bool(row.get("blocker"))
            items.append({"status": "blocked" if blocked else "unknown", "known": blocked,
                          "source": "report", "object": compact_text(row.get("object")),
                          "recorded_at": report.get("checked_at"),
                          "reasons": [compact_text(row.get("stage")), compact_text(row.get("blocker"))]})
        if not matched:
            items.append({"status": "unknown", "known": False, "source": "report",
                          "reasons": ["report has no publication receipt"]})
    status = ("blocked" if any(item["status"] == "blocked" for item in items)
              else "failed" if any(item["status"] == "failed" for item in items)
              else "verified" if items and all(item["status"] == "verified" for item in items)
              else "unknown")
    return {"status": status, "known": status != "unknown", "items": items,
            "reasons": [] if items else ["no publication receipts"],
            "basis": "recorded_receipts_only"}


def dashboard_checks(components: dict[str, Any], publication: dict[str, Any]) -> dict[str, Any]:
    def safe(value: Any) -> Any:
        if isinstance(value, dict):
            return {key: safe(item) for key, item in value.items() if key != "report_ref"}
        if isinstance(value, list):
            return [safe(item) for item in value]
        if isinstance(value, str):
            return re.sub(r"(?:[A-Za-z]:[\\/]|(?<!\w)/)[^\s;]+", "[path]", value)
        return value
    return {"components": safe(components), "publication": safe(publication)}


def build_dashboard_snapshot(
    usage: dict[str, Any],
    state: dict[str, Any],
    *,
    date: str,
    complete: bool,
    streak_reset_reason: str | None,
    components: dict[str, Any] | None = None,
    publication: dict[str, Any] | None = None,
) -> dict[str, Any]:
    used = {
        str(item.get("skill")): item
        for item in usage.get("classifications", {}).get("已用", [])
        if isinstance(item, dict) and item.get("skill")
    }
    evidence = usage.get("usage_evidence", {})
    streaks = state.get("unseen_streaks", {})
    rows: list[dict[str, Any]] = []
    for item in usage.get("skill_inventory", []):
        if not isinstance(item, dict) or not item.get("skill"):
            continue
        skill = str(item["skill"])
        active_hosts = sorted(str(host) for host in item.get("active_hosts", []))
        counts = used.get(skill, {})
        codex = int(counts.get("codex_requests", 0))
        claude = int(counts.get("claude_requests", counts.get("claude_skill_calls", 0)))
        agy = int(counts.get("agy_requests", 0))
        total = codex + claude + agy
        zero_streak = int(streaks.get(skill, {}).get("count", 0)) if total == 0 else 0
        source_only = not active_hosts
        review_candidate = bool(
            complete
            and not source_only
            and total == 0
            and zero_streak >= UNSEEN_STREAK_THRESHOLD
        )
        if source_only:
            status = "source_only"
        elif review_candidate:
            status = "review"
        elif total:
            status = "observed"
        else:
            status = "zero"
        evidence_kinds = sorted(
            {
                str(kind)
                for event in evidence.get(skill, [])
                if isinstance(event, dict)
                for kind in event.get("evidence_kinds", [event.get("kind")])
                if kind
            }
        )
        rows.append(
            {
                "skill": skill,
                "active_hosts": active_hosts,
                "counts": {"codex": codex, "claude": claude, "agy": agy, "total": total},
                "zero_streak": zero_streak,
                "review_candidate": review_candidate,
                "status": status,
                "evidence_kinds": evidence_kinds,
            }
        )
    counts = {
        "skills": len(rows),
        "active": sum(row["status"] != "source_only" for row in rows),
        "observed": sum(row["status"] == "observed" for row in rows),
        "zero": sum(row["status"] in {"zero", "review"} for row in rows),
        "review": sum(row["status"] == "review" for row in rows),
        "source_only": sum(row["status"] == "source_only" for row in rows),
    }
    warnings = usage.get("warnings", {})
    findings = state.get("findings", {})
    current_findings: list[dict[str, Any]] = []
    historical_count = 0
    status_counts: dict[str, int] = {}
    for finding in findings.values():
        if not isinstance(finding, dict):
            continue
        status = str(finding.get("status") or "")
        status_counts[status] = status_counts.get(status, 0) + 1
        if status in HISTORICAL_FINDING_STATUSES:
            historical_count += 1
            continue
        if status in TERMINAL_FINDING_STATUSES or status in {"observed", ""}:
            continue
        current_findings.append(
            {
                "id": finding.get("id"),
                "title": compact_text(finding.get("title"), 200),
                "skill": compact_text((finding.get("proposal") or {}).get("skills", [""])[:1] or finding.get("subject"), 200),
                "status": status,
                "severity": finding.get("severity"),
                "source": finding.get("source"),
            }
        )
    current_findings.sort(key=lambda item: (str(item.get("severity") or ""), str(item.get("skill") or "")))
    coverage: dict[str, Any] = {
        "codex_is_observed_lower_bound": True,
        "missing_roots": list(warnings.get("missing_roots", [])),
        "missing_optional_roots": list(warnings.get("missing_optional_roots", [])),
        "parse_error_count": int(warnings.get("parse_error_count", 0)),
        "unmapped_request_count": int(warnings.get("unmapped_request_count", 0)),
        "truncated_user_record_count": int(warnings.get("truncated_user_record_count", 0)),
    }
    budget = usage.get("agy_context_budget")
    if isinstance(budget, dict):
        coverage["agy_context_budget"] = {
            "basis": str(budget.get("basis") or ""),
            "is_estimate": bool(budget.get("is_estimate", True)),
            "budget_bytes": int(budget.get("budget_bytes", 0)),
            "config_excluded_count": int(budget.get("config_excluded_count", 0)),
            "total_skills": int(budget.get("total_skills", 0)),
            "total_bytes": int(budget.get("total_bytes", 0)),
            "included_count": int(budget.get("included_count", 0)),
            "estimated_excluded_count": int(budget.get("estimated_excluded_count", 0)),
            "estimated_excluded_skills": [
                str(item) for item in budget.get("estimated_excluded_skills", [])
            ],
        }
    return {
        "schema_version": 1,
        "date": date,
        "generated_at": now_iso(),
        "complete": complete,
        **dashboard_checks(components or {}, publication or publication_status(state)),
        "streak_reset_reason": streak_reset_reason,
        "window": usage.get("window"),
        "count_unit": usage.get("configuration", {}).get("count_unit"),
        "coverage": coverage,
        "counts": counts,
        "findings": {
            "current": current_findings,
            "current_count": len(current_findings),
            "historical_count": historical_count,
            "by_status": dict(sorted(status_counts.items())),
        },
        "skills": sorted(rows, key=lambda row: row["skill"].lower()),
    }


def render_usage_dashboard(
    usage: dict[str, Any],
    state: dict[str, Any],
    reports_root: Path,
    *,
    date: str,
    complete: bool,
    streak_reset_reason: str | None,
    components: dict[str, Any] | None = None,
    publication: dict[str, Any] | None = None,
) -> dict[str, Any]:
    dashboard_root = reports_root / "usage" / "dashboard"
    data_root = dashboard_root / "data"
    snapshot = build_dashboard_snapshot(
        usage,
        state,
        date=date,
        complete=complete,
        streak_reset_reason=streak_reset_reason,
        components=components,
        publication=publication,
    )
    snapshot_path = data_root / f"{date}.json"
    atomic_write_json(snapshot_path, snapshot)

    snapshots: list[dict[str, Any]] = []
    for path in sorted(data_root.glob("*.json"), reverse=True)[:12]:
        payload, error = load_json_file(path)
        if error or not isinstance(payload, dict) or payload.get("schema_version") != 1:
            continue
        snapshots.append(payload)
    template = DEFAULT_DASHBOARD_TEMPLATE.read_text(encoding="utf-8")
    serialized = json.dumps(snapshots, ensure_ascii=False, separators=(",", ":"))
    serialized = serialized.replace("</", "<\\/")
    marker = "__SKILL_USAGE_DATA__"
    if marker not in template:
        raise StateError("dashboard template is missing its data marker")
    html = template.replace(marker, serialized)
    index_path = dashboard_root / "index.html"
    atomic_write_text(index_path, html)
    return {
        "valid": True,
        "index": relative_report_ref(index_path, reports_root),
        "snapshot": relative_report_ref(snapshot_path, reports_root),
        "weeks_embedded": len(snapshots),
    }


class StateLock:
    def __init__(self, state_path: Path, timeout: float = LOCK_TIMEOUT_SECONDS) -> None:
        self.path = Path(f"{state_path}.lock")
        self.timeout = timeout
        self.handle: Any = None

    def __enter__(self) -> "StateLock":
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.handle = self.path.open("a+b")
        self.handle.seek(0, os.SEEK_END)
        if self.handle.tell() == 0:
            self.handle.write(b"0")
            self.handle.flush()
        deadline = time.monotonic() + self.timeout
        while True:
            try:
                self.handle.seek(0)
                if os.name == "nt" and msvcrt is not None:
                    msvcrt.locking(self.handle.fileno(), msvcrt.LK_NBLCK, 1)
                elif fcntl is not None:  # pragma: no cover - exercised on CI
                    fcntl.flock(self.handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                else:  # pragma: no cover
                    raise RuntimeError("No cross-process file lock implementation is available")
                return self
            except (OSError, RuntimeError) as exc:
                if time.monotonic() >= deadline:
                    self.handle.close()
                    self.handle = None
                    raise LockConflict(f"state lock is busy: {self.path}") from exc
                time.sleep(0.05)

    def __exit__(self, exc_type: Any, exc: Any, traceback: Any) -> None:
        if self.handle is None:
            return
        try:
            self.handle.seek(0)
            if os.name == "nt" and msvcrt is not None:
                msvcrt.locking(self.handle.fileno(), msvcrt.LK_UNLCK, 1)
            elif fcntl is not None:  # pragma: no cover
                fcntl.flock(self.handle.fileno(), fcntl.LOCK_UN)
        finally:
            self.handle.close()
            self.handle = None


def new_state() -> dict[str, Any]:
    timestamp = now_iso()
    return {
        "schema_version": SCHEMA_VERSION,
        "created_at": timestamp,
        "updated_at": timestamp,
        "scope_fingerprint": None,
        "usage_semantics_version": USAGE_SEMANTICS_VERSION,
        "unseen_streaks": {},
        "findings": {},
        "queue": [],
        "batches": [],
        "runs": [],
    }


def validate_state(state: Any) -> dict[str, Any]:
    if isinstance(state, dict) and "discovery" in state:
        try:
            DISCOVERY.validate_extension(state["discovery"])
        except ValueError as exc:
            raise StateError(str(exc)) from exc
    if not isinstance(state, dict):
        raise StateError("state root must be an object")
    if state.get("schema_version") != SCHEMA_VERSION:
        raise StateError(
            f"unsupported state schema_version: {state.get('schema_version')!r}; expected {SCHEMA_VERSION}"
        )
    required_types = {
        "unseen_streaks": dict,
        "findings": dict,
        "queue": list,
        "batches": list,
        "runs": list,
    }
    for key, expected_type in required_types.items():
        if not isinstance(state.get(key), expected_type):
            raise StateError(f"state field {key!r} must be {expected_type.__name__}")
    for finding_id, finding in state["findings"].items():
        if not isinstance(finding_id, str) or not isinstance(finding, dict):
            raise StateError("state findings must map string IDs to objects")
        if finding.get("id") != finding_id:
            raise StateError(f"finding {finding_id!r} has a mismatched id")
        required_finding_fields = (
            "source",
            "severity",
            "title",
            "evidence_summary",
            "evidence_fingerprint",
            "proposal_fingerprint",
            "source_fingerprint",
            "status",
        )
        if any(field not in finding for field in required_finding_fields):
            raise StateError(f"finding {finding_id!r} is missing required fields")
        if any(
            not isinstance(finding.get(field), str)
            for field in required_finding_fields
            if field != "proposal_fingerprint"
        ):
            raise StateError(f"finding {finding_id!r} has invalid field types")
        if finding.get("proposal_fingerprint") is not None and not isinstance(
            finding.get("proposal_fingerprint"), str
        ):
            raise StateError(f"finding {finding_id!r} has an invalid proposal fingerprint")
    for finding_id in state["queue"]:
        if not isinstance(finding_id, str):
            raise StateError("state queue entries must be finding IDs")
        if finding_id not in state["findings"]:
            raise StateError(f"state queue references unknown finding {finding_id!r}")
    batch_ids: set[str] = set()
    for batch in state["batches"]:
        if not isinstance(batch, dict) or not isinstance(batch.get("id"), str):
            raise StateError("state batches must contain string IDs")
        if batch["id"] in batch_ids:
            raise StateError(f"duplicate batch id: {batch['id']}")
        batch_ids.add(batch["id"])
        if not isinstance(batch.get("status"), str) or not isinstance(batch.get("items"), list):
            raise StateError(f"batch {batch['id']!r} has invalid status or items")
        if any(
            not isinstance(item, dict) or not isinstance(item.get("finding_id"), str)
            for item in batch["items"]
        ):
            raise StateError(f"batch {batch['id']!r} has an invalid item")
    if any(not isinstance(run, dict) for run in state["runs"]):
        raise StateError("state runs must contain objects")
    return state


def load_state(state_path: Path) -> tuple[dict[str, Any], bool]:
    if not state_path.exists():
        return new_state(), True
    try:
        raw = state_path.read_text(encoding="utf-8")
        parsed = json.loads(raw)
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise StateError(f"state file could not be read without loss: {exc}") from exc
    return validate_state(parsed), False


def save_state(state_path: Path, state: dict[str, Any]) -> None:
    validate_state(state)
    state["updated_at"] = now_iso()
    atomic_write_json(state_path, state)


def fatal_payload(kind: str, detail: str, state_path: Path) -> dict[str, Any]:
    finding_id = stable_finding_id("weekly_review_state", state_path.name, kind)
    return {
        "status": "blocked",
        "fatal_finding": {
            "id": finding_id,
            "severity": "critical",
            "title": "周检状态不可安全更新",
            "detail": compact_text(detail),
            "suggested_action": "保留原状态文件，修复格式或解除锁冲突后重试；不要自动重建。",
        },
    }


def missed_use_alertable(evidences: list[dict[str, Any]]) -> bool:
    """Return True only for a genuine miss observed in adjacent complete weeks."""
    if not evidences:
        return False
    dates = sorted({str(item.get("week_start") or "") for item in evidences if item.get("week_start")})
    if len(dates) < MISSED_USE_ALERT_WEEKS:
        return False
    try:
        parsed = [datetime.fromisoformat(value).date() for value in dates[-MISSED_USE_ALERT_WEEKS:]]
    except ValueError:
        return False
    return (parsed[-1] - parsed[-2]).days == 7


def proposal(
    action: str,
    summary: str,
    targets: Iterable[str],
    *,
    skills: Iterable[str] = (),
    dependencies: Iterable[str] = (),
    requires_runtime_sync: bool = True,
    candidate_workspace: str | None = None,
) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "action": compact_text(action, 120),
        "summary": compact_text(summary, 1000),
        "targets": normalize_targets(targets),
        "skills": sorted(set(normalize_targets(skills))),
        "dependencies": sorted(set(str(value) for value in dependencies if value)),
        "requires_runtime_sync": bool(requires_runtime_sync),
    }
    if candidate_workspace:
        payload["candidate_workspace"] = compact_text(candidate_workspace, 500)
    return payload


def make_observation(
    *,
    kind: str,
    source: str,
    subject: str,
    purpose: str,
    severity: str,
    title: str,
    evidence_summary: str,
    evidence: Any,
    suggested_proposal: dict[str, Any] | None,
    report_refs: Iterable[str],
    queueable: bool = True,
    needs_facts: bool = False,
    fact_questions: Iterable[str] = (),
    skills_root: Path,
) -> dict[str, Any]:
    finding_id = stable_finding_id(kind, subject, purpose)
    proposed = copy.deepcopy(suggested_proposal)
    targets = proposed.get("targets", []) if proposed else []
    return {
        "id": finding_id,
        "kind": kind,
        "source": source,
        "subject": compact_text(subject, 300),
        "purpose": compact_text(purpose, 300),
        "severity": severity,
        "title": compact_text(title, 300),
        "evidence_summary": compact_text(evidence_summary, 1000),
        "evidence_fingerprint": fingerprint(evidence),
        "proposal": proposed,
        "proposal_fingerprint": fingerprint(proposed) if proposed else None,
        "source_fingerprint": source_fingerprint(skills_root, targets),
        "report_refs": sorted(set(str(value) for value in report_refs if value)),
        "queueable": queueable,
        "needs_facts": needs_facts,
        "fact_questions": [compact_text(value, 500) for value in fact_questions if value][:2],
    }


def load_json_file(path: Path) -> tuple[Any | None, str | None]:
    try:
        return json.loads(path.read_text(encoding="utf-8")), None
    except FileNotFoundError:
        return None, "missing"
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        return None, f"invalid: {exc.__class__.__name__}: {exc}"


def summary_is_valid(payload: Any, audit: str, date: str) -> tuple[bool, str | None]:
    if not isinstance(payload, dict):
        return False, "summary root is not an object"
    expected_versions: dict[str, Any] = {
        "upstream": 1,
        "hygiene": "flat-skill-tree-v1",
        "usage": USAGE_AUDIT_VERSION,
    }
    key = "schema_version" if audit == "upstream" else "version"
    version_matches = (
        payload.get(key) in SUPPORTED_USAGE_AUDIT_VERSIONS
        if audit == "usage"
        else payload.get(key) == expected_versions[audit]
    )
    if not version_matches:
        return False, f"unexpected {key}: {payload.get(key)!r}"
    if payload.get("date") != date:
        return False, f"summary date {payload.get('date')!r} does not match {date!r}"
    if audit == "hygiene" and not isinstance(payload.get("findings"), dict):
        return False, "hygiene summary has no findings object"
    if audit == "usage" and not isinstance(payload.get("classifications"), dict):
        return False, "usage summary has no classifications object"
    if audit == "upstream" and not isinstance(payload.get("sources"), list):
        return False, "upstream summary has no sources list"
    if audit == "upstream":
        for field in (
            "candidate_conflicts",
            "registry_coverage_gaps",
            "registry_missing_skills",
            "unreferenced_mirror_failures",
        ):
            if field in payload and not isinstance(payload[field], list):
                return False, f"upstream summary field {field!r} is not a list"
    if audit == "hygiene":
        for field, value in payload["findings"].items():
            if field != "no_action_notes" and not isinstance(value, list):
                return False, f"hygiene finding category {field!r} is not a list"
    if audit == "usage":
        if not isinstance(payload.get("warnings"), dict):
            return False, "usage summary has no warnings object"
        if not isinstance(payload.get("skill_inventory"), list):
            return False, "usage summary has no skill_inventory list"
        window = payload.get("window")
        if (
            not isinstance(window, dict)
            or not isinstance(window.get("start"), str)
            or not isinstance(window.get("end"), str)
        ):
            return False, "usage summary has no complete weekly window"
        if payload.get("configuration", {}).get("count_unit") != "request":
            return False, "usage summary count unit is not request"
        if not isinstance(payload.get("configuration", {}).get("agy_history_roots"), list):
            return False, "usage summary is missing agy_history_roots configuration"
        for field, value in payload["classifications"].items():
            if not isinstance(value, list):
                return False, f"usage classification {field!r} is not a list"
    return True, None


def upstream_check_evidence(summary: dict[str, Any]) -> dict[str, Any]:
    """Separate a readable report from successful source checks, including reuse."""
    checked_statuses = {
        "up_to_date", "no_relevant_change", "already_reviewed", "provenance_only",
        "review_required", "awaiting_approval", "license_review_required",
    }
    reasons: list[str] = []
    source_checks: list[dict[str, Any]] = []
    for index, row in enumerate(summary.get("sources", [])):
        if not isinstance(row, dict):
            reasons.append(f"source row {index} is invalid")
            source_checks.append({"source": str(index), "remote_checked": False})
            continue
        source = str(row.get("source") or row.get("skill") or index)
        status = row.get("status")
        checked_at = row.get("last_successful_check_at")
        remote_attempt = row.get("last_remote_check_attempt_at")
        remote_status = row.get("last_remote_check_status")
        # A later local report may retain this day's successful refresh.
        # Require the same observed commit and a timestamp within that report's
        # requested Shanghai date; generated_at is a rendering time, not a check.
        same_day_success = False
        try:
            successful_at = datetime.fromisoformat(str(checked_at).replace("Z", "+00:00"))
            generated_at = datetime.fromisoformat(str(summary.get("generated_at")).replace("Z", "+00:00"))
            remote_at = datetime.fromisoformat(str(remote_attempt).replace("Z", "+00:00"))
            # A report for the fixed weekly window may be regenerated after
            # midnight (for example, after repairing a mirror).  In that
            # case the successful check belongs to the report render day,
            # while ``summary.date`` remains the audited window date.
            same_day_success = bool(
                successful_at.tzinfo is not None and generated_at.tzinfo is not None
                and successful_at.astimezone(ZoneInfo(DEFAULT_USAGE_TIMEZONE)).date()
                == generated_at.astimezone(ZoneInfo(DEFAULT_USAGE_TIMEZONE)).date()
                and successful_at <= generated_at
                and remote_at == successful_at
            )
        except (TypeError, ValueError):
            pass
        remote_checked = bool(
            status in checked_statuses and remote_status in checked_statuses and same_day_success
            and row.get("last_successful_check_commit")
            and row.get("last_successful_check_commit") == row.get("current_commit")
        )
        if status in checked_statuses and not (remote_attempt and remote_status):
            remote_checked = None  # Older reports cannot establish latest remote-attempt outcome.
        source_checks.append({"source": source, "status": status, "remote_checked": remote_checked})
        if status not in checked_statuses:
            reasons.append(f"{source}: source check incomplete ({status})")
        elif remote_checked is None:
            reasons.append(f"{source}: latest remote check evidence is unknown")
        elif not remote_checked:
            reasons.append(f"{source}: no successful remote check evidence for this report (latest remote status: {remote_status})")
    error_count = summary.get("check_error_count", 0)
    if error_count:
        reasons.append(f"upstream report records {error_count} check errors")
    if summary.get("unreferenced_mirror_failures") and not error_count:
        reasons.append("unreferenced mirror checks failed")
    if summary.get("registry_coverage_gaps") and not error_count:
        reasons.append("source registry coverage is incomplete")
    if summary.get("candidate_conflicts") and not error_count:
        reasons.append("candidate validation is incomplete")
    return {
        "checks_complete": not reasons,
        "remote_checked": (False if any(row["remote_checked"] is False for row in source_checks)
                           else None if not source_checks or any(row["remote_checked"] is None for row in source_checks)
                           else True),
        "check_reasons": reasons,
        "source_checks": source_checks,
    }


def run_process(name: str, command: list[str], cwd: Path, summary_path: Path) -> dict[str, Any]:
    before = file_sha256(summary_path) if summary_path.is_file() else None
    environment = os.environ.copy()
    environment["PYTHONUTF8"] = "1"
    environment["PYTHONIOENCODING"] = "utf-8"
    started = time.monotonic()
    try:
        completed = subprocess.run(
            command,
            cwd=cwd,
            env=environment,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=1800,
            check=False,
        )
        exit_code: int | None = completed.returncode
        stdout = compact_text(completed.stdout, MAX_COMMAND_DETAIL)
        stderr = compact_text(completed.stderr, MAX_COMMAND_DETAIL)
        error = None
    except (OSError, subprocess.TimeoutExpired) as exc:
        exit_code = None
        stdout = ""
        stderr = ""
        error = compact_text(f"{exc.__class__.__name__}: {exc}", MAX_COMMAND_DETAIL)
    after = file_sha256(summary_path) if summary_path.is_file() else None
    return {
        "name": name,
        "exit_code": exit_code,
        "duration_seconds": round(time.monotonic() - started, 3),
        "summary_exists": summary_path.is_file(),
        "summary_changed": before != after,
        "stdout": stdout,
        "stderr": stderr,
        "error": error,
    }


def run_audits(
    *,
    agents_root: Path,
    skills_root: Path,
    reports_root: Path,
    date: str,
    usage_window_start: str,
    usage_window_end: str,
    usage_timezone: str,
    reuse_reports: bool,
    private_skills_root: Path | None = None,
    private_registry: Path | None = None,
    dependency_roots: tuple[Path, ...] | None = None,
) -> tuple[dict[str, Any], dict[str, Path]]:
    paths = {
        "upstream": reports_root / date / "summary.json",
        "hygiene": reports_root / "manifests" / date / "summary.json",
        "usage": reports_root / "usage" / "manifests" / date / "summary.json",
    }
    if private_skills_root is not None:
        paths["upstream_private"] = reports_root / "private" / date / "summary.json"
        paths["hygiene_private"] = reports_root / "private" / "manifests" / date / "summary.json"
    if reuse_reports:
        return {
            name: {
                "name": name,
                "exit_code": None,
                "duration_seconds": 0.0,
                "summary_exists": path.is_file(),
                "summary_changed": False,
                "stdout": "",
                "stderr": "",
                "error": None,
                "reused": True,
            }
            for name, path in paths.items()
        }, paths

    # The distribution roots are read-only evidence of separately installed siblings:
    # CC Switch's unified storage first, then its own config root.
    # Explicit roots replace this default; an empty tuple disables fallback.
    if dependency_roots is None:
        home = Path.home()
        dependency_roots = tuple(
            root for root in (home / ".agents" / "skills", home / ".cc-switch" / "skills")
            if root.is_dir()
        )
    dependency_options = [arg for root in dependency_roots
                          for arg in ("--dependency-root", str(root.resolve()))]
    python = sys.executable
    commands = {
        "upstream": [
            python,
            str(skills_root / "agent-rules" / "scripts" / "skill_upstream_maintenance.py"),
            "weekly-run",
            "--registry",
            str(agents_root / "upstream" / "skill-sources.toml"),
            "--mirrors-registry",
            str(agents_root / "upstream" / "repo-mirrors.toml"),
            "--skills-root",
            str(skills_root),
            "--reports-root",
            str(reports_root),
            "--date",
            date,
            "--json",
        ],
        "hygiene": [
            python,
            str(skills_root / "skill-check" / "scripts" / "audit_skill_tree.py"),
            "scan",
            "--root",
            str(skills_root),
            "--reports-root",
            str(reports_root),
            "--date",
            date,
            "--json",
        ],
        "usage": [
            python,
            str(skills_root / "skill-check" / "scripts" / "audit_skill_usage.py"),
            "--reports-root",
            str(reports_root),
            "--date",
            date,
            "--window-start",
            usage_window_start,
            "--window-end",
            usage_window_end,
            "--timezone",
            usage_timezone,
            "--count-unit",
            "request",
            "--hygiene-summary",
            str(paths["hygiene"]),
            "--json",
        ],
    }
    results: dict[str, Any] = {}
    if private_skills_root is not None:
        private_command = "weekly-run"
        try:
            registry_data = tomllib.loads(private_registry.read_text(encoding="utf-8"))
            entries = registry_data.get("skill", [])
            if (registry_data.get("schema_version") == 1 and isinstance(entries, list)
                    and all(isinstance(row, dict) and row.get("status") == "none" for row in entries)):
                private_command = "report"
        except (OSError, UnicodeError, tomllib.TOMLDecodeError):
            pass  # The upstream command retains authoritative validation/errors.
        commands["upstream_private"] = [
            python, str(skills_root / "agent-rules" / "scripts" / "skill_upstream_maintenance.py"),
            private_command, "--registry", str(private_registry),
            "--mirrors-registry", str(agents_root / "upstream" / "repo-mirrors.toml"),
            "--skills-root", str(private_skills_root), "--source-scope", "private",
            "--reports-root", str(reports_root / "private"), "--date", date, "--json",
        ]
        commands["hygiene_private"] = [
            python, str(skills_root / "skill-check" / "scripts" / "audit_skill_tree.py"),
            "scan", "--root", str(private_skills_root), "--reports-root", str(reports_root / "private"),
            "--date", date, "--json",
        ]
    for name in ("hygiene", "hygiene_private"):
        if name in commands:
            commands[name].extend(dependency_options)
    for name in paths:
        results[name] = run_process(name, commands[name], agents_root, paths[name])
    return results, paths


def private_observations(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Keep private findings visible without targeting the public execution root."""
    for item in items:
        item["subject"] = "private:" + item["subject"]
        item["id"] = stable_finding_id(item["kind"], item["subject"], item["purpose"])
        item["source"] += "_private"
        item["title"] = "私有 / " + item["title"]
        item["proposal"] = None
        item["proposal_fingerprint"] = None
        item["needs_facts"] = True
        item["fact_questions"] = ["请在私有源码及登记中核对这项证据，确定是否需要形成私有候选；此项不授权公开源码修改。"]
    return items


def discovery_observations(report: dict[str, Any], skills_root: Path) -> list[dict[str, Any]]:
    return [make_observation(
        kind=row["kind"], source="discovery", subject=row["skill_key"], purpose=row["id"],
        severity="medium", title=f"{row['skill_key']} 待人工复核",
        evidence_summary=row["summary"], evidence=row["evidence"], suggested_proposal=None,
        report_refs=[], needs_facts=True,
        fact_questions=["请核对来源、收益及本地行为证据；若需修改，先按现有来源确认与隔离候选流程形成具体建议。"],
        skills_root=skills_root,
    ) for row in report.get("reviews", [])]


def scan_failure_observation(
    audit: str,
    detail: str,
    report_ref: str,
    skills_root: Path,
) -> dict[str, Any]:
    target = "agent-rules" if audit == "upstream" else "skill-check"
    return make_observation(
        kind="scan_failure",
        source=audit,
        subject=audit,
        purpose="restore-complete-weekly-scan",
        severity="critical",
        title=f"{audit} 周检结果不完整",
        evidence_summary=detail,
        evidence={"audit": audit, "detail": detail},
        suggested_proposal=proposal(
            "修复周检入口",
            f"修复 {audit} 扫描或报告格式，并以同一范围重新运行完整周检。",
            [target],
            skills=[target],
            requires_runtime_sync=True,
        ),
        report_refs=[report_ref],
        skills_root=skills_root,
    )


def registry_gap_targets(summary: dict[str, Any], gap: Any) -> list[str]:
    values: Any = None
    if isinstance(gap, dict):
        values = gap.get("skills")
        if values is None and gap.get("skill"):
            values = [gap["skill"]]
    if values is None:
        values = summary.get("registry_missing_skills", [])
    if not isinstance(values, list):
        values = []
    return normalize_targets(values) or ["agent-rules"]


def extract_upstream_observations(
    summary: dict[str, Any], report_ref: str, skills_root: Path
) -> list[dict[str, Any]]:
    observations: list[dict[str, Any]] = []
    benign_statuses = {
        "already_reviewed",
        "no_relevant_change",
        "provenance_only",
        "up_to_date",
    }
    for conflict in summary.get("candidate_conflicts", []):
        if not isinstance(conflict, dict):
            continue
        skill = str(conflict.get("skill") or "unknown-skill")
        observations.append(
            make_observation(
                kind="upstream_candidate_conflict",
                source="upstream",
                subject=skill,
                purpose="resolve-candidate-conflict",
                severity="critical",
                title=f"{skill} 的隔离候选发生冲突",
                evidence_summary=compact_text(conflict),
                evidence=conflict,
                suggested_proposal=proposal(
                    "重建技能级候选",
                    f"保留正式技能不变，从同一源码快照重新合成 {skill} 的全部上游候选并复测。",
                    [skill],
                    skills=[skill],
                ),
                report_refs=[report_ref],
                skills_root=skills_root,
            )
        )

    for gap in summary.get("registry_coverage_gaps", []):
        gap_text = compact_text(gap)
        subject = str(gap.get("skill") if isinstance(gap, dict) else gap_text)
        targets = registry_gap_targets(summary, gap)
        target_label = ", ".join(f"`{target}`" for target in targets)
        observations.append(
            make_observation(
                kind="upstream_registry_gap",
                source="upstream",
                subject=subject or "registry",
                purpose="repair-source-coverage",
                severity="high",
                title="上游来源登记存在覆盖缺口",
                evidence_summary=gap_text,
                evidence=gap,
                suggested_proposal=proposal(
                    "补齐来源登记",
                    "核对缺口技能的真实来源状态；确认后只补机器可读登记和生成页，不自动认定新上游。",
                    targets,
                    skills=targets,
                ),
                report_refs=[report_ref],
                needs_facts=True,
                fact_questions=[
                    f"{target_label} 是否确实需要纳入上游来源登记？",
                    "如果需要，已确认的仓库、仓内路径和许可证证据是什么？",
                ],
                skills_root=skills_root,
            )
        )

    rows = list(summary.get("sources", [])) + list(summary.get("unreferenced_mirror_failures", []))
    for row in rows:
        if not isinstance(row, dict):
            continue
        status = str(row.get("status") or "unknown")
        skill = str(row.get("skill") or row.get("mirror") or "unregistered-mirror")
        source_id = str(row.get("source") or row.get("mirror") or "unknown-source")
        subject = f"{skill}:{source_id}"
        if status in benign_statuses:
            observations.append(
                make_observation(
                    kind="upstream_source_benign",
                    source="upstream",
                    subject=subject,
                    purpose="retire-resolved-upstream-review",
                    severity="medium",
                    title=f"{skill} 的来源已回到已审核或最新状态",
                    evidence_summary=f"上游来源 {source_id} 当前为 {status}。",
                    evidence={
                        "status": status,
                        "current_commit": row.get("current_commit"),
                        "last_reviewed_commit": row.get("last_reviewed_commit"),
                    },
                    suggested_proposal=None,
                    report_refs=[report_ref],
                    queueable=False,
                    skills_root=skills_root,
                )
            )
            continue
        if status == "review_required":
            observations.append(
                make_observation(
                    kind="upstream_review_required",
                    source="upstream",
                    subject=subject,
                    purpose="prepare-isolated-candidate",
                    severity="medium",
                    title=f"{skill} 的上游变化需要隔离评估",
                    evidence_summary=compact_text(row.get("changed") or row),
                    evidence={
                        "status": status,
                        "current_commit": row.get("current_commit"),
                        "changed": row.get("changed", []),
                    },
                    suggested_proposal=proposal(
                        "准备隔离候选",
                        f"在报告目录中评估 {skill} 的上游变化；只有收益、测试、许可证和风险门全部通过后才进入用户批准队列。",
                        [skill],
                        skills=[skill],
                    ),
                    report_refs=[report_ref],
                    queueable=False,
                    skills_root=skills_root,
                )
            )
            continue
        if status == "awaiting_approval":
            workspace = str(row.get("review_workspace") or "")
            observations.append(
                make_observation(
                    kind="upstream_candidate",
                    source="upstream",
                    subject=subject,
                    purpose="apply-reviewed-upstream-candidate",
                    severity="high",
                    title=f"{skill} 有已评估的上游修改候选",
                    evidence_summary=(
                        f"候选已通过收益、测试、许可证和风险门；上游提交 "
                        f"{row.get('current_commit') or 'unknown'}。"
                    ),
                    evidence={
                        "status": status,
                        "current_commit": row.get("current_commit"),
                        "workspace": workspace,
                        "source_count": row.get("review_source_count"),
                    },
                    suggested_proposal=proposal(
                        "应用已审核候选",
                        f"应用 {skill} 的技能级隔离候选，完成复测、接受基线更新、精确提交、推送和双端运行时同步。",
                        [skill],
                        skills=[skill],
                        candidate_workspace=workspace,
                    ),
                    report_refs=[report_ref, workspace] if workspace else [report_ref],
                    skills_root=skills_root,
                )
            )
            continue

        diagnostic = row.get("error") or row.get("original_error") or row.get("mirror_details") or row
        approval_scope = row.get("approval_scope") or row.get("approval_required")
        # The display label may be a mirror ID. Only an explicit skill can be a repair target.
        target = row.get("skill")
        has_target = isinstance(target, str) and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]*", target) is not None
        observations.append(
            make_observation(
                kind="upstream_diagnostic",
                source="upstream",
                subject=subject,
                purpose=f"repair-{status}",
                severity="critical" if status in {"mirror_blocked", "mirror_manager_failed"} else "high",
                title=f"{skill} 上游检查异常：{status}",
                evidence_summary=compact_text(diagnostic),
                evidence={
                    "status": status,
                    "current_commit": row.get("current_commit"),
                    "error": diagnostic,
                    "impact": row.get("impact"),
                    "approval_scope": approval_scope,
                },
                suggested_proposal=proposal(
                    "修复上游检查异常",
                    compact_text(
                        row.get("repair_steps")
                        or row.get("next_steps")
                        or row.get("suggested_action")
                        or f"按报告中的隔离边界修复 {subject}，随后重跑周检。",
                        1000,
                    ),
                    [target],
                    skills=[target],
                ) if has_target else None,
                needs_facts=not has_target,
                fact_questions=[] if has_target else ["请核对该来源是否影响本地技能，还是只需修复镜像或来源登记。"],
                report_refs=[report_ref],
                skills_root=skills_root,
            )
        )
    return observations


def hygiene_targets(item: dict[str, Any]) -> list[str]:
    values = []
    for key in ("path", "left", "right"):
        if item.get(key):
            skill = target_skill_name(str(item[key]))
            if skill:
                values.append(skill)
    return normalize_targets(values)


def extract_hygiene_observations(
    summary: dict[str, Any], report_ref: str, skills_root: Path
) -> list[dict[str, Any]]:
    observations: list[dict[str, Any]] = []
    findings = summary.get("findings", {})
    category_names = (
        "directory_structure_problems",
        "duplicate_candidates",
        "name_mismatch",
        "overlap_candidates",
        "link_or_path_issues",
        "broken_items",
    )
    for category in category_names:
        for item in findings.get(category, []):
            if not isinstance(item, dict):
                continue
            targets = hygiene_targets(item) or ["skill-check"]
            subject = "+".join(targets)
            kind = str(item.get("kind") or category)
            serious = item.get("severity") == "严重问题"
            needs_facts = kind in {
                "directory_structure",
                "duplicate_candidate",
                "missing_skill_md",
                "overlap_candidate",
            }
            title = str(item.get("title") or item.get("detail") or category)
            detail = str(item.get("detail") or title)
            action = str(item.get("suggested_action") or "人工复核")
            if kind in {"duplicate_candidate", "overlap_candidate"}:
                fact_questions = [
                    f"`{targets[0]}` 与 `{targets[-1]}` 的目标、输入、输出和执行方式是否实际相同？",
                    "是否存在仍需保留的旧入口、兼容名称或不同触发场景？",
                ]
            elif needs_facts:
                fact_questions = [
                    f"`{item.get('path') or subject}` 是正式技能、工作材料还是历史副本？",
                    "是否有其他任务或运行时仍依赖这个位置或名称？",
                ]
            else:
                fact_questions = []
            observations.append(
                make_observation(
                    kind=f"hygiene_{kind}",
                    source="hygiene",
                    subject=subject,
                    purpose=f"{action}:{kind}",
                    severity="critical" if serious else "medium",
                    title=title,
                    evidence_summary=detail,
                    evidence={key: item.get(key) for key in sorted(item)},
                    suggested_proposal=proposal(
                        action,
                        f"{action}：{detail}",
                        targets,
                        skills=targets,
                    ),
                    report_refs=[report_ref],
                    needs_facts=needs_facts,
                    fact_questions=fact_questions,
                    skills_root=skills_root,
                )
            )
            observations[-1]["evidence_items"] = [copy.deepcopy(item)]

    # Several nested paths can share the legacy top-level subject and purpose.
    # Merge them once, in stable order, instead of repeatedly invalidating the
    # same finding during one scan. Keep the legacy ID and every concrete path.
    grouped: dict[str, list[dict[str, Any]]] = {}
    for observation in observations:
        grouped.setdefault(observation["id"], []).append(observation)
    result: list[dict[str, Any]] = []
    for entries in grouped.values():
        unique = {entry["evidence_fingerprint"]: entry for entry in entries}
        ordered = [unique[key] for key in sorted(unique)]
        combined = copy.deepcopy(ordered[0])
        if len(ordered) > 1:
            combined["evidence_items"] = [
                item for entry in ordered for item in entry["evidence_items"]
            ]
            combined["evidence_fingerprint"] = fingerprint(combined["evidence_items"])
            combined["severity"] = (
                "critical" if any(entry["severity"] == "critical" for entry in ordered)
                else combined["severity"]
            )
            combined["evidence_summary"] = compact_text(
                f"{len(ordered)} 个独立位置；完整路径见 evidence_items。"
                + "；".join(entry["evidence_summary"] for entry in ordered), 1000
            )
            if combined["needs_facts"]:
                combined["fact_questions"] = [
                    f"`{combined['subject']}` 下列出的 {len(ordered)} 个位置分别是正式技能、工作材料还是历史副本？",
                    "是否有其他任务或运行时独立依赖这些位置或名称？",
                ]
        result.append(combined)
    return result


def usage_evidence_complete(summary: dict[str, Any]) -> tuple[bool, list[str]]:
    warnings = summary.get("warnings", {})
    reasons: list[str] = []
    if warnings.get("missing_roots"):
        reasons.append("missing roots")
    if warnings.get("parse_error_count"):
        reasons.append("parse errors")
    if warnings.get("missing_field_count"):
        reasons.append("missing target fields")
    if warnings.get("unmapped_request_count"):
        reasons.append("usage evidence could not be mapped to user requests")
    if warnings.get("truncated_user_record_count"):
        reasons.append("truncated user records")
    if warnings.get("hygiene_summary_warning"):
        reasons.append("invalid hygiene summary")
    return not reasons, reasons


def evidence_scope_fingerprint(
    upstream: dict[str, Any], hygiene: dict[str, Any], usage: dict[str, Any]
) -> str:
    source_ids = sorted(
        (str(row.get("skill")), str(row.get("source")))
        for row in upstream.get("sources", [])
        if isinstance(row, dict)
    )
    inventory = sorted(
        str(row.get("skill"))
        for row in usage.get("skill_inventory", [])
        if isinstance(row, dict)
    )
    return fingerprint(
        {
            "upstream_sources": source_ids,
            "hygiene_root": hygiene.get("root"),
            "hygiene_version": hygiene.get("version"),
            "usage_configuration": usage.get("configuration"),
            "usage_inventory": inventory,
        }
    )


def update_unseen_streaks(
    state: dict[str, Any],
    usage: dict[str, Any] | None,
    *,
    complete: bool,
    scope_value: str | None,
    date: str,
) -> tuple[dict[str, int], str | None]:
    streaks = state["unseen_streaks"]
    if not complete or not usage or not scope_value:
        for entry in streaks.values():
            if isinstance(entry, dict):
                entry["count"] = 0
                entry["last_reset_date"] = date
        return {}, "incomplete_scan"

    semantics_changed = state.get("usage_semantics_version") != USAGE_SEMANTICS_VERSION
    if semantics_changed:
        for entry in streaks.values():
            if isinstance(entry, dict):
                entry["count"] = 0
                entry["last_reset_date"] = date
        state["usage_semantics_version"] = USAGE_SEMANTICS_VERSION
    state["scope_fingerprint"] = scope_value
    inventory = {
        str(item.get("skill")): sorted(str(host) for host in item.get("active_hosts", []))
        for item in usage.get("skill_inventory", [])
        if isinstance(item, dict) and item.get("skill")
    }
    configuration = usage.get("configuration", {})
    scope_signatures = {
        skill: fingerprint(
            {
                "skill": skill,
                "active_hosts": active_hosts,
                "usage_version": usage.get("version"),
                "count_unit": configuration.get("count_unit"),
            }
        )
        for skill, active_hosts in inventory.items()
    }
    window = usage.get("window", {})
    window_start = str(window.get("start") or "")
    window_end = str(window.get("end") or "")
    used = {
        str(item.get("skill"))
        for item in usage.get("classifications", {}).get("已用", [])
        if isinstance(item, dict)
    }
    unseen = {
        str(item.get("skill"))
        for item in usage.get("classifications", {}).get("历史内未见使用", [])
        if isinstance(item, dict)
        and (
            item.get("active_hosts")
            or inventory.get(str(item.get("skill")))
            or str(item.get("skill")) not in inventory
        )
    }
    for skill in used:
        entry = streaks.setdefault(skill, {"count": 0})
        entry["count"] = 0
        entry["last_used_date"] = date
        entry["last_counted_date"] = date
        entry["last_window_end"] = window_end
        entry["scope_signature"] = scope_signatures.get(skill)
    counts: dict[str, int] = {}
    gap_detected = False
    for skill in unseen:
        entry = streaks.setdefault(skill, {"count": 0})
        signature = scope_signatures.get(skill)
        scope_changed = entry.get("scope_signature") not in {None, signature}
        if scope_changed:
            entry["count"] = 0
            entry["last_reset_date"] = date
        if entry.get("last_counted_date") != date and entry.get("last_window_end") != window_end:
            previous_end = str(entry.get("last_window_end") or "")
            if previous_end and previous_end != window_start and not semantics_changed and not scope_changed:
                entry["count"] = 1
                entry["last_reset_date"] = date
                gap_detected = True
            else:
                entry["count"] = int(entry.get("count", 0)) + 1
            entry["last_counted_date"] = date
            entry["last_window_end"] = window_end
        entry["scope_signature"] = signature
        counts[skill] = int(entry.get("count", 0))
    for skill, entry in streaks.items():
        if skill not in used and skill not in unseen and isinstance(entry, dict):
            entry["count"] = 0
            entry["last_reset_date"] = date
    if semantics_changed:
        return counts, "usage_semantics_changed"
    if gap_detected:
        return counts, "window_gap"
    return counts, None


def extract_usage_observations(
    summary: dict[str, Any],
    report_ref: str,
    skills_root: Path,
    unseen_counts: dict[str, int],
    missed_history: dict[str, list[dict[str, Any]]] | None = None,
) -> list[dict[str, Any]]:
    observations: list[dict[str, Any]] = []
    classifications = summary.get("classifications", {})

    grouped_candidates: dict[str, list[dict[str, Any]]] = {}
    for item in classifications.get("疑似漏用", []):
        if isinstance(item, dict) and item.get("skill"):
            grouped_candidates.setdefault(str(item["skill"]), []).append(item)
    for skill, items in sorted(grouped_candidates.items()):
        evidence_rows = [
            {
                "host": item.get("host"),
                "source": item.get("source"),
                "matched_terms": item.get("matched_terms"),
                "score": item.get("score"),
                "week_start": summary.get("window", {}).get("start"),
            }
            for item in items[:5]
        ]
        previous = (missed_history or {}).get(skill, [])
        combined = [*previous, *evidence_rows]
        alertable = missed_use_alertable(combined)
        proposal_ready = alertable
        observations.append(
            make_observation(
                kind="suspected_missed_use",
                source="usage",
                subject=skill,
                purpose="repair-trigger-boundary",
                severity="medium",
                title=f"{skill} 真实漏用已进入面板",
                evidence_summary=(
                    f"发现 {len(items)} 条已排除内部正文和规则正文的候选；"
                    + ("相邻两周均出现，进入人工复核。" if alertable else "首次出现只记录，不主动询问。")
                ),
                evidence=evidence_rows,
                suggested_proposal=(
                    proposal(
                        "复核真实漏用",
                        f"{skill} 在相邻两个完整周均出现真实漏用；先核对是否为触发描述或执行遗漏，再形成修改建议。",
                        [skill],
                        skills=[skill],
                    )
                    if proposal_ready
                    else None
                ),
                report_refs=[report_ref],
                queueable=alertable,
                needs_facts=False,
                skills_root=skills_root,
            )
        )

    four_week_redundant: set[str] = set()
    for item in classifications.get("可能冗余", []):
        if not isinstance(item, dict) or not item.get("skill"):
            continue
        skill = str(item["skill"])
        if unseen_counts.get(skill, 0) < UNSEEN_STREAK_THRESHOLD:
            continue
        four_week_redundant.add(skill)
        related = [str(value) for value in item.get("related_skills", [])]
        targets = [skill, *related]
        observations.append(
            make_observation(
                kind="possible_redundancy",
                source="usage",
                subject="+".join(targets),
                purpose="review-redundancy",
                severity="medium",
                title=f"{skill} 进入可能冗余人工复核候选",
                evidence_summary=str(item.get("reason") or "历史内未见使用并与目录重叠发现相交。"),
                evidence=item,
                suggested_proposal=proposal(
                    "人工复核",
                    f"比较 {', '.join(targets)} 的目标、输入、输出和触发场景；只有实际高度重合时才形成合并或归档方案。",
                    targets,
                    skills=targets,
                ),
                report_refs=[report_ref],
                needs_facts=True,
                fact_questions=[
                    f"`{skill}` 与 {', '.join(related) or '相关技能'} 在你的实际工作里是否承担相同产物？",
                    f"`{skill}` 是否仍有独立入口、兼容需求或只点名调用的场景？",
                ],
                skills_root=skills_root,
            )
        )

    for skill, count in sorted(unseen_counts.items()):
        if count < UNSEEN_STREAK_THRESHOLD or skill in four_week_redundant:
            continue
        observations.append(
            make_observation(
                kind="unseen_four_complete_weeks",
                source="usage",
                subject=skill,
                purpose="review-unused-skill",
                severity="medium",
                title=f"{skill} 连续 {count} 次完整周检未见使用证据",
                evidence_summary="未见记录不等于实际未使用；需结合你的真实调用方式判断。",
                evidence={"skill": skill, "complete_week_streak": count},
                suggested_proposal=proposal(
                    "人工复核",
                    f"复核 {skill} 的保留、自动触发或点名调用边界；不因未见使用证据自动删除、归档或降级。",
                    [skill],
                    skills=[skill],
                ),
                report_refs=[report_ref],
                needs_facts=True,
                fact_questions=[
                    f"你目前是否还会在 Codex、Claude 或 Antigravity 中使用 `{skill}`？",
                    f"如果会，通常是显式点名 `{skill}`，还是希望它根据任务描述自动触发？",
                ],
                skills_root=skills_root,
            )
        )
    return observations


def remember_missed_use_history(state: dict[str, Any], usage: dict[str, Any]) -> None:
    """Retain only the current and immediately previous complete week."""
    window = usage.get("window") or {}
    week_start = str(window.get("start") or "")
    if not week_start:
        return
    history = state.setdefault("missed_use_history", {})
    current: dict[str, list[dict[str, Any]]] = {}
    for item in usage.get("classifications", {}).get("疑似漏用", []):
        if not isinstance(item, dict) or not item.get("skill"):
            continue
        row = {
            "host": item.get("host"),
            "source": item.get("source"),
            "matched_terms": item.get("matched_terms"),
            "score": item.get("score"),
            "week_start": week_start,
        }
        current.setdefault(str(item["skill"]), []).append(row)
    try:
        current_date = datetime.fromisoformat(week_start).date()
    except ValueError:
        return
    for skill in set(history) | set(current):
        rows = [*history.get(skill, []), *current.get(skill, [])]
        kept = []
        for row in rows:
            try:
                row_date = datetime.fromisoformat(str(row.get("week_start"))).date()
            except ValueError:
                continue
            if (current_date - row_date).days in {0, 7}:
                kept.append(row)
        if kept:
            history[skill] = kept[-20:]
        else:
            history.pop(skill, None)


def invalidate_batches_for_finding(
    state: dict[str, Any], finding_id: str, reason: str, *, changed_finding: bool = True
) -> list[str]:
    invalidated: list[str] = []
    for batch in state["batches"]:
        if batch.get("status") not in INVALIDATABLE_BATCH_STATUSES:
            continue
        if finding_id not in {item.get("finding_id") for item in batch.get("items", [])}:
            continue
        batch["status"] = "stale"
        batch["stale_reason"] = compact_text(reason)
        batch["stale_at"] = now_iso()
        invalidated.append(str(batch.get("id")))
        for item in batch.get("items", []):
            other_id = item.get("finding_id")
            if other_id == finding_id and changed_finding:
                continue
            other = state["findings"].get(other_id)
            if other and other.get("status") == "execution_pending":
                other["status"] = "approved"
    return invalidated


def advance_retry_source_baseline(
    state: dict[str, Any],
    finding: dict[str, Any],
    skills_root: Path,
    *,
    event: str,
    timestamp: str,
) -> tuple[dict[str, Any] | None, str | None]:
    current, error = verified_retry_source_fingerprint(skills_root, finding)
    if error or current is None:
        return None, error or "retry source baseline could not be verified"
    previous = finding.get("source_fingerprint")
    invalidated: list[str] = []
    changed = current != previous
    if changed:
        invalidated = invalidate_batches_for_finding(
            state,
            finding["id"],
            "verified retry source baseline advanced to the recorded execution commit",
        )
        finding["source_fingerprint"] = current
        finding.setdefault("history", []).append(
            {
                "event": event,
                "previous_source_fingerprint": previous,
                "source_fingerprint": current,
                "execution_commit": finding.get("execution", {}).get("commit"),
                "recorded_at": timestamp,
            }
        )
    return {
        "changed": changed,
        "source_fingerprint": current,
        "invalidated_batches": invalidated,
    }, None


def recover_legacy_retry_source_baselines(
    state: dict[str, Any], skills_root: Path
) -> list[str]:
    recovered: list[str] = []
    for finding in state["findings"].values():
        if finding.get("status") != "waiting_evidence":
            continue
        if finding.get("execution", {}).get("outcome") != "failed":
            continue
        if finding.get("decision", {}).get("value") != "approved":
            continue
        has_blocked_retry = any(
            batch.get("status") == "blocked"
            and any(
                item.get("finding_id") == finding.get("id")
                and item.get("status") == "blocked_drift"
                for item in batch.get("items", [])
            )
            for batch in state["batches"]
        )
        if not has_blocked_retry:
            continue
        result, error = advance_retry_source_baseline(
            state,
            finding,
            skills_root,
            event="legacy_retry_source_baseline_recovered",
            timestamp=now_iso(),
        )
        if error or not result or not result["changed"]:
            continue
        finding["status"] = "approved"
        finding["decision"]["source_fingerprint"] = result["source_fingerprint"]
        remove_from_queue(state, finding["id"])
        recovered.append(finding["id"])
    return recovered


def recover_blocked_source_baselines(
    state: dict[str, Any], skills_root: Path, reports_root: Path, date: str
) -> list[str]:
    """Rebind an approved item after prepare-execution recorded transient drift.

    A prepare attempt can observe a source tree while a candidate is being
    finalized, mark the item blocked, and leave the approved finding waiting
    for evidence.  Once the tree settles, the frozen evidence/proposal and
    the blocked item's source fingerprint are still authoritative.  Rebind
    only when the current tree exactly matches that frozen item; never infer a
    new proposal or bypass a changed source baseline.
    """
    recovered: list[str] = []
    for finding in state["findings"].values():
        if finding.get("status") != "waiting_evidence":
            continue
        if finding.get("execution") or finding.get("decision", {}).get("value") != "approved":
            continue
        for batch in state.get("batches", []):
            if batch.get("status") != "blocked":
                continue
            item = next(
                (entry for entry in batch.get("items", [])
                 if entry.get("finding_id") == finding.get("id")
                 and entry.get("status") == "blocked_drift"),
                None,
            )
            if item is None:
                continue
            if item.get("evidence_fingerprint") != finding.get("evidence_fingerprint"):
                continue
            if item.get("proposal_fingerprint") != finding.get("proposal_fingerprint"):
                continue
            current = source_fingerprint(skills_root, item.get("targets", []))
            # A blocked batch may have been frozen immediately before the
            # already-authorized release was written.  Rebind only when the
            # dated report contains matching successful sync and VerifyOnly
            # receipts for the current source commit and exact skill set.
            try:
                head = subprocess.run(
                    ["git", "rev-parse", "HEAD"], cwd=skills_root,
                    capture_output=True, text=True, check=True,
                ).stdout.strip().lower()
                target_set = sorted(set(item.get("skills", [])))
                receipts = []
                for path in (reports_root / date).rglob("*.json"):
                    try:
                        payload = json.loads(path.read_text(encoding="utf-8"))
                    except (OSError, ValueError):
                        continue
                    if not isinstance(payload, dict):
                        continue
                    if (
                        payload.get("status") == "runtime_active"
                        and payload.get("expected_remote_commit", "").lower() == head
                        and sorted(payload.get("source", {}).get("changed_skills", [])) == target_set
                    ):
                        receipts.append(payload)
                if not any(not p.get("verify_only") for p in receipts):
                    continue
                if not any(p.get("verify_only") is True for p in receipts):
                    continue
                if subprocess.run(
                    ["git", "status", "--porcelain", "--", *target_set],
                    cwd=skills_root, capture_output=True, text=True,
                ).stdout.strip():
                    continue
            except (OSError, subprocess.SubprocessError):
                continue
            batch["status"] = "stale"
            batch["stale_reason"] = "verified source baseline settled after transient drift"
            batch["stale_at"] = now_iso()
            item["source_fingerprint"] = current
            finding["status"] = "approved"
            finding["decision"]["source_fingerprint"] = current
            finding.setdefault("history", []).append({
                "event": "blocked_source_baseline_recovered",
                "source_fingerprint": current,
                "batch_id": batch.get("id"),
                "recorded_at": now_iso(),
            })
            remove_from_queue(state, finding["id"])
            recovered.append(finding["id"])
            break
    return recovered


def verified_release_source_fingerprint(
    skills_root: Path, reports_root: Path, date: str, targets: Iterable[str]
) -> str | None:
    """Return the current source fingerprint when dated release receipts prove it."""
    target_set = sorted(set(targets))
    if not target_set:
        return None
    try:
        head = subprocess.run(
            ["git", "rev-parse", "HEAD"], cwd=skills_root,
            capture_output=True, text=True, check=True,
        ).stdout.strip().lower()
        if subprocess.run(
            ["git", "status", "--porcelain", "--", *target_set],
            cwd=skills_root, capture_output=True, text=True,
        ).stdout.strip():
            return None
        receipts: list[dict[str, Any]] = []
        for path in (reports_root / date).rglob("*.json"):
            try:
                payload = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            if not isinstance(payload, dict):
                continue
            if (
                payload.get("status") == "runtime_active"
                and payload.get("expected_remote_commit", "").lower() == head
                and sorted(payload.get("source", {}).get("changed_skills", [])) == target_set
            ):
                receipts.append(payload)
        if any(not p.get("verify_only") for p in receipts) and any(
            p.get("verify_only") is True for p in receipts
        ):
            return source_fingerprint(skills_root, target_set)
    except (OSError, subprocess.SubprocessError):
        return None
    return None


def archive_finding(finding: dict[str, Any], date: str, reason: str) -> None:
    previous_status = finding.get("status")
    finding["status"] = "archived"
    finding["archived_date"] = date
    finding["archive_reason"] = compact_text(reason, 500)
    finding.setdefault("history", []).append({
        "event": "archived",
        "date": date,
        "previous_status": previous_status,
        "reason": compact_text(reason, 500),
    })


def upstream_source_is_benign(finding: dict[str, Any], observations: list[dict[str, Any]]) -> bool:
    subject = str(finding.get("subject") or "")
    for observation in observations:
        if observation.get("subject") != subject or observation.get("source") != "upstream":
            continue
        if observation.get("kind") != "upstream_source_benign":
            continue
        evidence = observation.get("evidence") or {}
        if evidence.get("status") in BENIGN_UPSTREAM_STATUSES:
            return True
    return False


def finding_changed(previous: dict[str, Any], observation: dict[str, Any]) -> bool:
    return (
        previous.get("evidence_fingerprint") != observation.get("evidence_fingerprint")
        or previous.get("proposal_fingerprint") != observation.get("proposal_fingerprint")
        or previous.get("source_fingerprint") != observation.get("source_fingerprint")
    )


def hygiene_paths(item: dict[str, Any]) -> tuple[str, ...]:
    """Normalized evidence paths for a directory-shape finding."""
    raw_paths: list[str] = []
    items = item.get("evidence_items")
    if isinstance(items, list):
        for entry in items:
            if isinstance(entry, dict) and entry.get("path"):
                raw_paths.append(str(entry["path"]))
    evidence = item.get("evidence")
    if isinstance(evidence, dict) and evidence.get("path"):
        raw_paths.append(str(evidence["path"]))
    normalized = {
        path.replace("\\", "/").strip().strip("/")
        for path in raw_paths
    }
    normalized.discard("")
    return tuple(sorted(normalized))


def _closed_hygiene_state(candidate: dict[str, Any]) -> bool:
    if candidate.get("status") not in TERMINAL_FINDING_STATUSES:
        return False
    decision = candidate.get("decision") or {}
    if decision.get("value") not in {"closed_after_facts", "rejected"}:
        return False
    return not (
        candidate.get("execution")
        or candidate.get("pending_revision")
        or candidate.get("requested_adjustment")
    )


def reusable_hygiene_close(
    previous: dict[str, Any], observation: dict[str, Any]
) -> dict[str, Any] | None:
    """Reuse a fact-based closure when the same paths still raise the same finding.

    Aggregation order and unrelated sibling entries can change the evidence
    fingerprint without changing the underlying directory fact. Only a
    fact-based closure of the same hygiene kind over the same path set is
    reused; approvals and execution records are never reused. A newly added
    path is new evidence and still reopens the finding.
    """
    if previous.get("source") not in {"hygiene", "hygiene_private"}:
        return None
    if observation.get("source") not in {"hygiene", "hygiene_private"}:
        return None
    if previous.get("kind") != observation.get("kind"):
        return None
    current_paths = hygiene_paths(observation)
    if not current_paths:
        return None
    candidates: list[dict[str, Any]] = [previous]
    for entry in previous.get("history", []) or []:
        reviewed = entry.get("previous") if isinstance(entry, dict) else None
        if isinstance(reviewed, dict):
            candidates.append(reviewed)
    for candidate in candidates:
        if not _closed_hygiene_state(candidate):
            continue
        previous_paths = hygiene_paths(candidate)
        if previous_paths and set(current_paths).issubset(set(previous_paths)):
            return candidate
    return None


def merge_observations(
    state: dict[str, Any],
    observations: list[dict[str, Any]],
    date: str,
    *,
    authoritative_sources: set[str] | None = None,
    skills_root: Path | None = None,
) -> dict[str, Any]:
    if authoritative_sources is None:
        authoritative_sources = {"upstream", "hygiene", "usage"}
    findings = state["findings"]
    queue = [finding_id for finding_id in state["queue"] if finding_id in findings]
    seen_ids: set[str] = set()
    new_critical: list[str] = []
    new_high: list[str] = []
    routine_candidates: list[str] = []
    routine_requeues: list[str] = []
    invalidated: list[str] = []

    for observation in observations:
        finding_id = observation["id"]
        if observation.get("kind") == "upstream_source_benign":
            continue
        seen_ids.add(finding_id)
        previous = findings.get(finding_id)
        # Compare scanner output with the scanner baseline, not with the
        # concrete proposal produced by record-decision's factual review.
        scan_baseline = {key: observation.get(key) for key in (
            "evidence_fingerprint", "proposal_fingerprint", "source_fingerprint"
        )}
        binding = previous.get("reviewed_proposal") if previous else None
        if binding and skills_root is not None and (
            binding.get("scan_baseline") == scan_baseline
            and binding.get("proposal_fingerprint") == previous.get("proposal_fingerprint")
            and previous.get("proposal_fingerprint") == fingerprint(previous.get("proposal"))
            and binding.get("source_fingerprint") == previous.get("source_fingerprint")
        ):
            observation = copy.deepcopy(observation)
            observation["proposal"] = copy.deepcopy(previous["proposal"])
            observation["proposal_fingerprint"] = previous["proposal_fingerprint"]
            observation["source_fingerprint"] = source_fingerprint(
                skills_root, previous["proposal"].get("targets", []))
        changed = False
        reappeared = False
        previous_status = previous.get("status") if previous else None
        if previous is None:
            current = copy.deepcopy(observation)
            current.update(
                {
                    "first_seen": date,
                    "last_seen": date,
                    "status": "observed" if not observation["queueable"] else "deferred",
                    "facts": [],
                    "history": [],
                }
            )
            findings[finding_id] = current
            if not observation["queueable"]:
                continue
        else:
            # Keep the rationale and facts attached to their old evidence before
            # invalidating the active decision. Hashes alone cannot recover it.
            previous_review = {
                key: copy.deepcopy(previous[key])
                for key in (
                    "decision", "execution", "facts", "status", "proposal",
                    "pending_revision", "requested_adjustment", "evidence_summary", "evidence_items",
                    "reviewed_proposal", "scan_baseline",
                )
                if key in previous
            }
            changed = finding_changed(previous, observation)
            reusable = reusable_hygiene_close(previous, observation)
            if reusable is not None:
                # The same directory fact was already closed after facts. A
                # re-aggregated evidence fingerprint is not new evidence, so
                # keep the closure instead of re-queuing the same hygiene item.
                previous.update(copy.deepcopy(observation))
                previous.update(
                    {
                        "decision": copy.deepcopy(reusable.get("decision")),
                        "facts": copy.deepcopy(reusable.get("facts", [])),
                        "status": "closed",
                        "last_seen": date,
                    }
                )
                continue
            previous_fingerprints = {
                "evidence_fingerprint": previous.get("evidence_fingerprint"),
                "proposal_fingerprint": previous.get("proposal_fingerprint"),
                "source_fingerprint": previous.get("source_fingerprint"),
            }
            preserved = {
                key: copy.deepcopy(previous.get(key))
                for key in (
                    "decision",
                    "execution",
                    "facts",
                    "first_seen",
                    "history",
                    "pending_revision",
                    "requested_adjustment",
                    "status",
                )
                if key in previous
            }
            previous.update(copy.deepcopy(observation))
            previous.update(preserved)
            previous["last_seen"] = date
            current = previous
            if changed:
                current.setdefault("history", []).append(
                    {
                        "event": "fingerprint_changed",
                        "date": date,
                        "previous": {**previous_fingerprints, **previous_review},
                    }
                )
                invalidated.extend(
                    invalidate_batches_for_finding(
                        state,
                        finding_id,
                        "finding evidence, proposal, or source baseline changed",
                    )
                )
                current.pop("decision", None)
                current.pop("execution", None)
                current.pop("pending_revision", None)
                current.pop("requested_adjustment", None)
                current.pop("reviewed_proposal", None)
                current["facts"] = []
                current["status"] = "deferred" if current["queueable"] else "observed"
            elif (
                previous_status == "resolved"
                and not current.get("decision")
                and not current.get("execution")
                and not current.get("facts")
                and not current.get("pending_revision")
                and not current.get("requested_adjustment")
            ):
                reappeared = True
                current["status"] = "deferred" if current["queueable"] else "observed"
                current.pop("resolved_date", None)

        current["scan_baseline"] = scan_baseline
        if (
            current.get("status") in {"deferred", "queued", "facts", "observed"}
            and not current.get("decision")
            and not current.get("execution")
            and not current.get("facts")
            and not current.get("pending_revision")
            and not current.get("requested_adjustment")
        ):
            # Returning to an already checked evidence/proposal/source triple
            # may reuse only a factual closure, never approval or execution.
            for entry in reversed(current.get("history", [])):
                reviewed = entry.get("previous", {})
                if not all(key in reviewed for key in (
                    "evidence_fingerprint", "proposal_fingerprint", "source_fingerprint"
                )) or finding_changed(reviewed, observation):
                    continue
                if (
                    reviewed.get("status") == "closed"
                    and reviewed.get("decision", {}).get("value") == "closed_after_facts"
                    and not reviewed.get("execution")
                    and not reviewed.get("pending_revision")
                    and not reviewed.get("requested_adjustment")
                ):
                    current["decision"] = copy.deepcopy(reviewed["decision"])
                    current["facts"] = copy.deepcopy(reviewed.get("facts", []))
                    current["status"] = "closed"
                # Empty scan snapshots are not decisions. A newer substantive
                # review supersedes earlier facts, even when it is not a closure.
                if any(reviewed.get(key) for key in (
                    "decision", "execution", "facts", "pending_revision", "requested_adjustment"
                )):
                    break

        if not current["queueable"]:
            current["status"] = "observed"
            continue
        if current.get("status") in {"deferred", "queued"}:
            if current["severity"] == "critical":
                new_critical.append(finding_id)
            elif current["severity"] == "high":
                new_high.append(finding_id)
            elif current.get("status") == "deferred":
                if reappeared or (changed and previous_status not in {None, "deferred", "observed"}):
                    routine_requeues.append(finding_id)
                else:
                    routine_candidates.append(finding_id)

    for finding_id, finding in findings.items():
        if finding_id in seen_ids:
            continue
        # A partial upstream report may still contain a fresh, source-level
        # observation for one subject while other mirrors are unavailable. In
        # that case retire an older pending diagnostic for the same source
        # object; keeping it at the head of the queue would ask the user to
        # repair an already recovered mirror. Unseen subjects remain pending
        # because the incomplete component is not authoritative for them.
        if (
            finding.get("source") == "upstream"
            and finding.get("status") in {
                "awaiting_decision", "deferred", "queued", "facts",
                "revising", "waiting_evidence", "observed",
            }
            and not finding.get("execution")
            and not finding.get("decision")
            and any(
                observation.get("source") == "upstream"
                and observation.get("subject") == finding.get("subject")
                and observation.get("kind") in {
                    "upstream_review_required",
                    "upstream_candidate",
                    "upstream_source_benign",
                }
                and observation.get("kind") != finding.get("kind")
                for observation in observations
            )
        ):
            archive_finding(
                finding,
                date,
                "superseded by a newer observation for the same upstream source object",
            )
            continue
        if finding.get("source") not in authoritative_sources:
            continue
        if finding.get("status") in {"execution_failed", "retry_pending", "completed"}:
            continue
        if (
            finding.get("source") == "upstream"
            and finding.get("kind") == "upstream_review_required"
            and upstream_source_is_benign(finding, observations)
        ):
            archive_finding(finding, date, "upstream source is already reviewed or up to date")
            continue
        if finding.get("source") == "discovery" and finding.get("status") in HISTORICAL_FINDING_STATUSES:
            continue
        if finding.get("status") == "execution_pending" and any(
            batch.get("status") in {"ready", "partial_failed"}
            and (item := batch_item(batch, finding_id)) is not None
            and item.get("status") == "pending"
            and not finding_changed(item, finding)
            and finding.get("decision", {}).get("value") == "approved"
            for batch in state.get("batches", [])
        ):
            continue
        resolved_hygiene_wait = (
            finding.get("status") == "waiting_evidence"
            and finding.get("source") in {"hygiene", "hygiene_private"}
            and finding.get("execution", {}).get("outcome") != "failed"
        )
        if resolved_hygiene_wait or (
            finding.get("status") not in TERMINAL_FINDING_STATUSES
            and finding.get("status") != "observed"
        ):
            invalidate_batches_for_finding(state, finding_id, "finding no longer appears in the latest scan")
            finding["status"] = "resolved"
            finding["resolved_date"] = date

    queue = [
        finding_id
        for finding_id in queue
        if findings.get(finding_id, {}).get("status") in PENDING_STATUSES
    ]
    for finding_id in reversed(new_critical):
        if finding_id not in queue:
            queue.insert(0, finding_id)
        findings[finding_id]["status"] = "queued"
    for finding_id in new_high:
        if finding_id not in queue:
            queue.append(finding_id)
        findings[finding_id]["status"] = "queued"

    for finding_id in sorted(set(routine_requeues)):
        if finding_id not in queue:
            queue.append(finding_id)
        findings[finding_id]["status"] = "queued"

    admitted_this_week = sum(
        1
        for finding in findings.values()
        if finding.get("routine_admitted_date") == date
    )
    added_routine: list[str] = []
    for finding_id in sorted(set(routine_candidates)):
        if admitted_this_week + len(added_routine) >= ROUTINE_QUEUE_LIMIT:
            findings[finding_id]["status"] = "deferred"
            continue
        if finding_id not in queue:
            queue.append(finding_id)
        findings[finding_id]["status"] = "queued"
        findings[finding_id]["routine_admitted_date"] = date
        added_routine.append(finding_id)
    state["queue"] = queue
    return {
        "observed": len(observations),
        "queued_critical": len(new_critical),
        "queued_high": len(new_high),
        "queued_routine": len(added_routine),
        "requeued_routine": len(set(routine_requeues)),
        "deferred_routine": max(0, len(set(routine_candidates)) - len(added_routine)),
        "invalidated_batches": sorted(set(invalidated)),
    }


def build_scan_report(
    *,
    date: str,
    command_results: dict[str, Any],
    validation: dict[str, Any],
    complete: bool,
    completeness_reasons: list[str],
    scope_value: str | None,
    streak_reset_reason: str | None,
    observations: list[dict[str, Any]],
    merge_result: dict[str, Any] | None,
    dashboard: dict[str, Any],
    components: dict[str, Any] | None = None,
    publication: dict[str, Any] | None = None,
) -> dict[str, Any]:
    return {
        "schema_version": SCHEMA_VERSION,
        "date": date,
        "generated_at": now_iso(),
        "complete": complete,
        "completeness_reasons": completeness_reasons,
        "components": components or {},
        "publication": publication or publication_status({}),
        "scope_fingerprint": scope_value,
        "streak_reset_reason": streak_reset_reason,
        "commands": command_results,
        "validation": validation,
        "observations": observations,
        "merge": merge_result,
        "dashboard": dashboard,
    }


def scan_usage_window(args, state, reports_root):
    """Pin a run's interval before collecting logs, even if collection later fails."""
    if args.usage_window_end:
        return usage_window_for_date(args.date, timezone_name=args.usage_timezone,
                                     explicit_end=args.usage_window_end)
    run_dir = reports_root / args.date
    pin = run_dir / "usage-window.json"
    zone = ZoneInfo(args.usage_timezone)

    def boundaries(window):
        start, end = (datetime.fromisoformat(window[key]) for key in ("start", "end"))
        if not start.tzinfo or not end.tzinfo or start >= end:
            raise StateError("Invalid saved usage window")
        return start.astimezone(zone).isoformat(), end.astimezone(zone).isoformat()

    if pin.exists():
        return boundaries(json.loads(pin.read_text(encoding="utf-8")))
    now = datetime.now(zone)
    start, end = (now - timedelta(days=7)).isoformat(), now.isoformat()
    for run in sorted(state["runs"], key=lambda item: item["date"], reverse=True):
        day = run["date"]
        if day > args.date:
            continue
        window = run.get("successful_usage_window")
        # Older runs only saved the window when every component succeeded.
        usage_ok = run.get("components", {}).get("usage", {}).get("complete", run.get("complete"))
        if not window and (usage_ok or day == args.date):
            manifest = reports_root / "usage" / "manifests" / day / "summary.json"
            if manifest.exists():
                window = json.loads(manifest.read_text(encoding="utf-8")).get("window")
        if window and window.get("start") and window.get("end"):
            old_start, old_end = boundaries(window)
            if day == args.date:
                start, end = old_start, old_end
            else:
                start = old_end
            break
    if not args.reuse_reports:
        boundaries({"start": start, "end": end})
        atomic_write_json(pin, {"start": start, "end": end})
    return start, end


@with_scan_tree_cache
def scan_command(args: argparse.Namespace) -> tuple[dict[str, Any], int]:
    agents_root = args.agents_root.resolve()
    skills_root = args.skills_root.resolve()
    reports_root = args.reports_root.resolve()
    state_path = args.state.resolve()
    private_root = (args.private_skills_root or agents_root / "private-skills").resolve()
    if not args.private_skills_root and not private_root.is_dir():
        private_root = None
    try:
        with StateLock(state_path, args.lock_timeout):
            history, _ = load_state(state_path)
            usage_window_start, usage_window_end = scan_usage_window(args, history, reports_root)
    except (StateError, LockConflict, OSError, ValueError) as exc:
        return fatal_payload(type(exc).__name__, str(exc), state_path), 3
    command_results, summary_paths = run_audits(
        agents_root=agents_root,
        skills_root=skills_root,
        reports_root=reports_root,
        date=args.date,
        usage_window_start=usage_window_start,
        usage_window_end=usage_window_end,
        usage_timezone=args.usage_timezone,
        reuse_reports=args.reuse_reports,
        private_skills_root=private_root,
        private_registry=args.private_registry or agents_root / "upstream" / "private-skill-sources.toml",
        dependency_roots=(() if args.no_installed_dependencies else
                          tuple(args.dependency_root) if args.dependency_root else None),
    )
    summaries: dict[str, dict[str, Any] | None] = {}
    validation: dict[str, Any] = {}
    observations: list[dict[str, Any]] = []
    completeness_reasons: list[str] = []
    dashboard_result: dict[str, Any] = {"valid": False, "error": "usage summary unavailable"}

    for audit in summary_paths:
        audit_type = audit.split("_")[0]
        payload, read_error = load_json_file(summary_paths[audit])
        valid, validation_error = summary_is_valid(payload, audit_type, args.date)
        if not args.reuse_reports:
            result = command_results[audit]
            exit_code = result.get("exit_code")
            upstream_partial = (
                audit_type == "upstream"
                and exit_code == 2
                and bool(result.get("summary_changed"))
            )
            if exit_code != 0 and not upstream_partial:
                valid = False
                validation_error = (
                    f"command exited with {exit_code!r}"
                    if result.get("summary_changed")
                    else "command failed and did not refresh its summary"
                )
        error = read_error or validation_error
        result = command_results[audit]
        command_detail = result.get("error") or result.get("stderr")
        if not command_detail and result.get("exit_code") not in {None, 0}:
            command_detail = result.get("stdout")
        if not valid and command_detail:
            error = compact_text(f"{error}; command detail: {command_detail}", 1000)
        validation[audit] = {
            "valid": valid,
            "error": error,
            "command_detail": compact_text(command_detail, 1000) if command_detail else None,
            "report_ref": relative_report_ref(summary_paths[audit], reports_root),
            "freshness": report_freshness(payload, date=args.date, reused=args.reuse_reports),
        }
        if not valid:
            completeness_reasons.append(f"{audit}: {error}")
            observations.append(
                scan_failure_observation(
                    audit,
                    f"{audit} report is incomplete: {error}",
                    validation[audit]["report_ref"],
                    skills_root,
                )
            )
            summaries[audit] = None
        else:
            summaries[audit] = payload
            if audit_type == "upstream":
                check_evidence = upstream_check_evidence(payload)
                validation[audit].update(check_evidence)
                completeness_reasons.extend(f"{audit}: {reason}" for reason in check_evidence["check_reasons"])

    if summaries["upstream"]:
        observations.extend(
            extract_upstream_observations(
                summaries["upstream"], validation["upstream"]["report_ref"], skills_root
            )
        )
    if summaries["hygiene"]:
        observations.extend(
            extract_hygiene_observations(
                summaries["hygiene"], validation["hygiene"]["report_ref"], skills_root
            )
        )

    if private_root is not None:
        for audit, extractor in (("upstream_private", extract_upstream_observations),
                                 ("hygiene_private", extract_hygiene_observations)):
            if summaries.get(audit):
                observations.extend(private_observations(extractor(
                    summaries[audit], validation[audit]["report_ref"], private_root)))

    usage_complete = False
    usage_reasons: list[str] = []
    if summaries["usage"]:
        usage_complete, usage_reasons = usage_evidence_complete(summaries["usage"])
        completeness_reasons.extend(f"usage: {reason}" for reason in usage_reasons)
    complete = all(summaries.values()) and usage_complete and all(
        entry.get("checks_complete", True) for entry in validation.values()
    )
    components = audit_components(validation, usage_complete=usage_complete, usage_reasons=usage_reasons)
    publication = publication_status({})
    scope_value = None
    if all(summaries.values()):
        scope_value = evidence_scope_fingerprint(
            summaries["upstream"], summaries["hygiene"], summaries["usage"]
        )

    report_path = reports_root / args.date / "weekly-review.json"
    discovery_result: dict[str, Any] = {}
    try:
        with StateLock(state_path, args.lock_timeout):
            state, _ = load_state(state_path)
            roots = {"public": skills_root}
            if private_root is not None:
                roots["private"] = private_root
            inventory, inventory_errors = DISCOVERY.read_inventory(
                roots, {"public": summaries.get("upstream"), "private": summaries.get("upstream_private")},
                DISCOVERY.local_content_digest)
            try:
                intake = None
                if args.discovery_input:
                    intake, intake_error = load_json_file(args.discovery_input)
                    if intake_error:
                        raise ValueError(intake_error)
                discovery_result = DISCOVERY.update_discovery(
                    state, inventory=inventory, date_value=args.date, intake=intake)
                discovery_result["inventory_errors"] = inventory_errors
                observations.extend(discovery_observations(discovery_result, skills_root))
            except (ValueError, KeyError, TypeError) as exc:
                discovery_result = {"error": str(exc), "inventory_errors": inventory_errors}
            if discovery_result.get("error") or inventory_errors:
                complete = False
                detail = compact_text(discovery_result.get("error") or inventory_errors)
                completeness_reasons.append("discovery: " + detail)
                observations.append(scan_failure_observation("discovery", detail, "", skills_root))
            unseen_counts, streak_reset_reason = update_unseen_streaks(
                state,
                summaries["usage"],
                complete=complete,
                scope_value=scope_value,
                date=args.date,
            )
            if summaries["usage"]:
                observations.extend(
                    extract_usage_observations(
                        summaries["usage"],
                        validation["usage"]["report_ref"],
                        skills_root,
                        unseen_counts,
                        state.get("missed_use_history", {}),
                    )
                )
            authoritative_sources = {
                audit for audit in summaries if audit != "usage" and summaries[audit] is not None
                and validation[audit].get("checks_complete", True)
            }
            if summaries["usage"] is not None and usage_complete:
                authoritative_sources.add("usage")
            merge_result = merge_observations(
                state,
                observations,
                args.date,
                authoritative_sources=authoritative_sources,
                skills_root=skills_root,
            )
            if summaries["usage"] and usage_complete:
                remember_missed_use_history(state, summaries["usage"])
            publication = publication_status(state, getattr(args, "publication_report", []))
            run_record = {
                "date": args.date,
                "completed_at": now_iso(),
                "complete": complete,
                "components": components,
                "publication": publication,
                "scope_fingerprint": scope_value,
                "streak_reset_reason": streak_reset_reason,
                "report_ref": relative_report_ref(report_path, reports_root),
                "observation_ids": [item["id"] for item in observations],
                "command_exit_codes": {
                    name: result.get("exit_code") for name, result in command_results.items()
                },
            }
            if components["usage"]["complete"] and summaries["usage"].get("window"):
                run_record["successful_usage_window"] = summaries["usage"]["window"]
            existing_run = next(
                (item for item in state["runs"] if item.get("date") == args.date), None
            )
            if existing_run is None:
                state["runs"].append(run_record)
            else:
                existing_run.update(run_record)
            save_state(state_path, state)
    except (StateError, LockConflict, OSError) as exc:
        failure = fatal_payload(exc.__class__.__name__, str(exc), state_path)
        report = build_scan_report(
            date=args.date,
            command_results=command_results,
            validation=validation,
            complete=False,
            completeness_reasons=[*completeness_reasons, str(exc)],
            scope_value=scope_value,
            streak_reset_reason="state_blocked",
            observations=observations,
            merge_result=None,
            dashboard={"valid": False, "error": "weekly review state is blocked"},
            components=components,
            publication=publication,
        )
        atomic_write_json(report_path, report)
        return {**failure, "scan_report": relative_report_ref(report_path, reports_root)}, 3

    try:
        dashboard_result = render_usage_dashboard(
            summaries["usage"] or {},
            state,
            reports_root,
            date=args.date,
            complete=complete,
            streak_reset_reason=streak_reset_reason,
            components=components,
            publication=publication,
        )
    except (OSError, UnicodeError, ValueError, StateError, json.JSONDecodeError) as exc:
        dashboard_result = {
            "valid": False,
            "error": compact_text(f"{exc.__class__.__name__}: {exc}", 1000),
        }

    report = build_scan_report(
        date=args.date,
        command_results=command_results,
        validation=validation,
        complete=complete,
        completeness_reasons=completeness_reasons,
        scope_value=scope_value,
        streak_reset_reason=streak_reset_reason,
        observations=observations,
        merge_result=merge_result,
        dashboard=dashboard_result,
        components=components,
        publication=publication,
    )
    report["discovery"] = discovery_result
    atomic_write_json(report_path, report)
    return {
        "status": "scanned",
        "date": args.date,
        "complete": complete,
        "completeness_reasons": completeness_reasons,
        "components": components,
        "publication": publication,
        "scan_report": relative_report_ref(report_path, reports_root),
        "state": relative_report_ref(state_path, reports_root),
        "merge": merge_result,
        "dashboard": dashboard_result,
        "discovery": discovery_result,
    }, 0 if complete else 2


def pending_approved_findings(state: dict[str, Any]) -> list[dict[str, Any]]:
    active_items = {
        item.get("finding_id")
        for batch in state["batches"]
        if batch.get("status") in ACTIVE_BATCH_STATUSES
        for item in batch.get("items", [])
    }
    return [
        finding
        for finding in state["findings"].values()
        if finding.get("status") == "approved" and finding.get("id") not in active_items
    ]


def select_queue_items(state: dict[str, Any]) -> list[dict[str, Any]]:
    candidates = [
        state["findings"].get(finding_id)
        for finding_id in state["queue"]
        if state["findings"].get(finding_id, {}).get("status") in PENDING_STATUSES
    ]
    candidates = [item for item in candidates if item]
    critical = [item for item in candidates if item.get("severity") == "critical"]
    if critical:
        return critical
    retries = [item for item in candidates if item.get("status") == "retry_pending"]
    if retries:
        return retries
    return candidates


def select_queue_item(state: dict[str, Any]) -> dict[str, Any] | None:
    items = select_queue_items(state)
    return items[0] if items else None


def fact_question_limit(finding: dict[str, Any]) -> int:
    return min(2, len(finding.get("fact_questions", [])))


def batch_question_payload(findings: list[dict[str, Any]]) -> dict[str, Any]:
    items=[]
    for finding in findings:
        proposed = finding.get("pending_revision") or finding.get("proposal") or {}
        items.append({
            "finding_id": finding["id"],
            "title": finding["title"],
            "skill": (proposed.get("skills") or [""])[0],
            "summary": proposed.get("summary") or finding["title"],
            "evidence": finding.get("evidence_summary", ""),
            "expected_evidence_fingerprint": finding["evidence_fingerprint"],
            "expected_proposal_fingerprint": finding.get("proposal_fingerprint"),
        })
    return {
        "status": "question",
        "question_type": "batch_decision",
        "batch_size": len(items),
        "items": items,
        "question": "以下已核实的修改建议可以一起确认；每项仍独立保留证据、测试和批准记录。是否全部批准？",
        "choices": ["全部批准", "逐项处理", "解释一下"],
    }


def question_payload(finding: dict[str, Any]) -> dict[str, Any]:
    status = finding.get("status")
    if status == "retry_pending":
        execution = finding.get("execution", {})
        question = (
            f"`{finding['title']}` 上次执行失败：{compact_text(execution.get('details'))}。"
            "是否按相同证据和方案重试？"
        )
        question_type = "retry"
    elif status == "facts":
        facts = finding.setdefault("facts", [])
        questions = finding.get("fact_questions", [])
        index = min(len(facts), max(0, len(questions) - 1))
        question = questions[index] if questions else "还需要什么事实才能判断是否形成修改建议？"
        question_type = "fact"
    elif status == "revising":
        pending = finding.get("pending_revision") or finding.get("proposal") or {}
        question = f"修订后的建议是：{pending.get('summary', '')} 是否批准这项修订后的修改？"
        question_type = "revision_decision"
    else:
        proposed = finding.get("proposal") or {}
        question = f"是否批准这项修改：{proposed.get('summary') or finding.get('title')}"
        question_type = "decision"
    return {
        "status": "question",
        "question_type": question_type,
        "finding_id": finding["id"],
        "severity": finding["severity"],
        "title": finding["title"],
        "evidence": finding["evidence_summary"],
        "evidence_items": finding.get("evidence_items", []),
        "proposal": finding.get("pending_revision") or finding.get("proposal"),
        "question": question,
        "choices": (["不批准", "解释一下"]
                    if question_type == "fact" and finding.get("proposal_fingerprint") is None
                    else ["批准", "不批准", "解释一下"]),
        "expected_evidence_fingerprint": finding["evidence_fingerprint"],
        "expected_proposal_fingerprint": finding.get("proposal_fingerprint"),
    }


def next_question_command(args: argparse.Namespace) -> tuple[dict[str, Any], int]:
    state_path = args.state.resolve()
    try:
        with StateLock(state_path, args.lock_timeout):
            state, created = load_state(state_path)
            if created:
                return {
                    "status": "not_initialized",
                    "message": "尚未运行完整周检。",
                }, 2
            selected = select_queue_items(state)
            finding = selected[0] if selected else None
            if finding is None:
                approved = pending_approved_findings(state)
                if approved:
                    return {
                        "status": "execution_ready",
                        "approved_count": len(approved),
                        "approved_finding_ids": [item["id"] for item in approved],
                        "message": "所有逐项问题已处理，可以生成一次最终执行确认。",
                    }, 0
                return {
                    "status": "empty",
                    "message": "本周没有需要决定的修改。",
                }, 0
            changed = False
            if finding.get("status") == "queued":
                if finding.get("needs_facts") and len(
                    finding.get("facts", [])
                ) < fact_question_limit(finding):
                    finding["status"] = "facts"
                else:
                    finding["status"] = "awaiting_decision"
                changed = True
            if changed:
                save_state(state_path, state)
            if (
                finding.get("status") == "awaiting_decision"
                and len(selected) > 1
                and all(
                    item.get("status") == "awaiting_decision"
                    and item.get("severity") != "critical"
                    for item in selected
                )
            ):
                return batch_question_payload(selected), 0
            return question_payload(finding), 0
    except (StateError, LockConflict, OSError) as exc:
        return fatal_payload(exc.__class__.__name__, str(exc), state_path), 3


def add_state_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--state", type=Path, default=DEFAULT_STATE_PATH)
    parser.add_argument("--lock-timeout", type=float, default=LOCK_TIMEOUT_SECONDS)
    parser.add_argument("--json", action="store_true")


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Combine weekly skill audits into one persistent, approval-gated review queue."
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    scan = subparsers.add_parser("scan", help="Run or ingest all weekly audits and merge findings.")
    add_state_arguments(scan)
    scan.add_argument("--date", default=today_local())
    scan.add_argument("--agents-root", type=Path, default=DEFAULT_AGENTS_ROOT)
    scan.add_argument("--skills-root", type=Path, default=DEFAULT_SKILLS_ROOT)
    scan.add_argument("--private-skills-root", type=Path, help="Defaults to agents-root/private-skills when present.")
    scan.add_argument("--private-registry", type=Path, help="Defaults to agents-root/upstream/private-skill-sources.toml.")
    dependency_group = scan.add_mutually_exclusive_group()
    dependency_group.add_argument("--dependency-root", type=Path, action="append", default=[],
                                  help="Read-only installed sibling root; repeatable, replaces the default "
                                       "existing ~/.agents/skills and ~/.cc-switch/skills.")
    dependency_group.add_argument("--no-installed-dependencies", action="store_true",
                                  help="Audit source links without installed sibling fallback.")
    scan.add_argument("--discovery-input", type=Path, help="Optional offline research triggers/results JSON; see weekly-review.md.")
    scan.add_argument("--reports-root", type=Path, default=DEFAULT_REPORTS_ROOT)
    scan.add_argument("--publication-report", type=Path, action="append", default=[],
                      help="Read an existing final-status publication blocker receipt; repeatable, read-only.")
    scan.add_argument(
        "--usage-window-end",
        help=(
            "Exclusive ISO-8601 end of the seven-day usage window. "
            "Without an override, continue from the last successful cutoff to collection time."
        ),
    )
    scan.add_argument(
        "--usage-timezone",
        default=DEFAULT_USAGE_TIMEZONE,
        help=f"Usage window timezone (default: {DEFAULT_USAGE_TIMEZONE}).",
    )
    scan.add_argument(
        "--reuse-reports",
        action="store_true",
        help="Do not rerun audit commands; ingest the report files for --date.",
    )

    next_question = subparsers.add_parser(
        "next-question", help="Return exactly one pending question or the fixed empty result."
    )
    add_state_arguments(next_question)

    record = subparsers.add_parser(
        "record-decision", help="Record one answer with optimistic fingerprint checks."
    )
    add_state_arguments(record)
    record.add_argument("--skills-root", type=Path, default=DEFAULT_SKILLS_ROOT)
    record.add_argument("--finding-id", required=True)
    record.add_argument("--expected-evidence-fingerprint", required=True)
    record.add_argument(
        "--expected-proposal-fingerprint",
        required=True,
        help="Use the literal value from next-question, or 'none' when it is null.",
    )
    record.add_argument("--answer", required=True)
    record.add_argument("--reason")
    record.add_argument(
        "--classification",
        choices=("auto", "approve", "reject", "explain", "adjust"),
        default="auto",
    )
    record.add_argument("--facts-outcome", choices=("close", "propose", "wait"))
    record.add_argument("--misrouted-facts-receipt", type=Path,
                        help="Original revision_staged receipt for correcting an unchanged scan hint misrouted by an older version")
    record.add_argument("--revised-proposal-json")

    batch_approve = subparsers.add_parser(
        "approve-batch",
        help="Approve all items in an already rendered decision list, with per-item fingerprint checks.",
    )
    add_state_arguments(batch_approve)
    batch_approve.add_argument("--selections", required=True)
    batch_approve.add_argument("--reason")

    prepare = subparsers.add_parser(
        "prepare-execution", help="Freeze approved findings and handle the one batch confirmation."
    )
    add_state_arguments(prepare)
    prepare.add_argument("--date", default=today_local())
    prepare.add_argument("--skills-root", type=Path, default=DEFAULT_SKILLS_ROOT)
    prepare.add_argument("--reports-root", type=Path, default=DEFAULT_REPORTS_ROOT)
    prepare.add_argument("--sync-helper", type=Path, default=DEFAULT_SYNC_HELPER)
    prepare.add_argument(
        "--decision", choices=("ask", "approve", "reject", "explain"), default="ask"
    )
    prepare.add_argument("--finding-id", action="append", default=[],
                         help="Select exact approved findings (repeatable; ask only)")
    prepare.add_argument("--batch-id")
    prepare.add_argument("--expected-batch-fingerprint")

    execution = subparsers.add_parser(
        "record-execution", help="Record one frozen batch item's execution result."
    )
    add_state_arguments(execution)
    execution.add_argument("--batch-id", required=True)
    execution.add_argument("--finding-id", required=True)
    execution.add_argument("--expected-proposal-fingerprint", required=True)
    execution.add_argument("--outcome", choices=("success", "failed", "blocked"), required=True)
    execution.add_argument("--details", required=True)
    execution.add_argument("--commit")
    execution.add_argument("--remote-sha")
    execution.add_argument("--recover-missing-observation", action="store_true")
    execution.add_argument("--sync-receipt", type=Path)
    execution.add_argument("--verify-receipt", type=Path)
    execution.add_argument("--expected-sync-receipt-sha256")
    execution.add_argument("--expected-verify-receipt-sha256")
    execution.add_argument(
        "--sync-status",
        choices=("not_run", "timed_out", "failed", "verified"),
        default="not_run",
    )
    execution.add_argument("--synced-skill", action="append", default=[])
    reconcile = subparsers.add_parser('reconcile-execution', help='Append verified successor evidence; preserve original history.')
    add_state_arguments(reconcile)
    reconcile.add_argument('--finding-id', required=True)
    reconcile.add_argument('--skills-root', type=Path, required=True)
    reconcile.add_argument('--reports-root', type=Path, required=True)
    reconcile.add_argument('--evidence', type=Path, required=True)
    reconcile.add_argument('--expected-evidence-sha256', required=True)
    mirror = subparsers.add_parser('resolve-mirror-diagnostic', help='Resolve a verified mirror-only repair without a publication claim.')
    add_state_arguments(mirror)
    mirror.add_argument('--agents-root', type=Path, required=True)
    mirror.add_argument('--reports-root', type=Path, required=True)
    mirror.add_argument('--batch-id', required=True)
    mirror.add_argument('--finding-id', required=True)
    mirror.add_argument('--expected-batch-fingerprint', required=True)
    mirror.add_argument('--expected-proposal-fingerprint', required=True)
    mirror.add_argument('--evidence', type=Path, required=True)
    mirror.add_argument('--expected-evidence-sha256', required=True)
    return normalize_cli_fingerprints(parser.parse_args(argv))


def normalize_cli_fingerprints(args: argparse.Namespace) -> argparse.Namespace:
    for field in ("expected_proposal_fingerprint", "expected_batch_fingerprint"):
        value = getattr(args, field, None)
        if isinstance(value, str) and value.strip().lower() in NULL_FINGERPRINT_VALUES:
            setattr(args, field, None)
    return args


def classify_answer(value: str) -> str:
    normalized = re.sub(r"[\s，。！？、,.!?]+", "", value or "").lower()
    if normalized in {
        "不批准",
        "不执行",
        "不同意",
        "拒绝",
        "否",
        "no",
        "先不批准",
        "暂不批准",
    } or normalized.startswith(("不批准", "不同意", "拒绝")):
        return "reject"
    if normalized in {
        "批准",
        "同意",
        "可以",
        "执行",
        "是",
        "yes",
        "ok",
        "确认",
        "确认执行",
        "可以执行",
        "开始执行",
        "批准执行",
        "行",
        "好",
        "行可以执行",
        "好可以执行",
    }:
        return "approve"
    if normalized in {
        "解释一下",
        "解释",
        "说明一下",
        "为什么",
        "explain",
        "没看懂",
        "不明白",
        "再解释一下",
        "说清楚",
    }:
        return "explain"
    return "adjust"


def parse_proposal_json(raw: str | None) -> dict[str, Any] | None:
    if raw is None:
        return None
    try:
        payload = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise ValueError(f"revised proposal is not valid JSON: {exc}") from exc
    if not isinstance(payload, dict):
        raise ValueError("revised proposal must be an object")
    required = ("action", "summary", "targets")
    missing = [key for key in required if key not in payload]
    if missing:
        raise ValueError(f"revised proposal is missing fields: {', '.join(missing)}")
    for field in ("action", "summary"):
        if not isinstance(payload[field], str) or not payload[field].strip():
            raise ValueError(f"revised proposal field {field!r} must be a non-empty string")
    for field in ("targets", "skills", "dependencies"):
        if field in payload and not isinstance(payload[field], list):
            raise ValueError(f"revised proposal field {field!r} must be a list")
    if "requires_runtime_sync" in payload and not isinstance(
        payload["requires_runtime_sync"], bool
    ):
        raise ValueError("revised proposal field 'requires_runtime_sync' must be a boolean")
    if "candidate_workspace" in payload and not isinstance(
        payload["candidate_workspace"], str
    ):
        raise ValueError("revised proposal field 'candidate_workspace' must be a string")
    parsed = proposal(
        str(payload["action"]),
        str(payload["summary"]),
        payload.get("targets", []),
        skills=payload.get("skills", []),
        dependencies=payload.get("dependencies", []),
        requires_runtime_sync=payload.get("requires_runtime_sync", True),
        candidate_workspace=payload.get("candidate_workspace"),
    )
    if not parsed["targets"]:
        raise ValueError("revised proposal must contain at least one relative target")
    return parsed


def decision_explanation(finding: dict[str, Any]) -> str:
    proposed = finding.get("pending_revision") or finding.get("proposal") or {}
    return compact_text(
        f"证据：{finding.get('evidence_summary', '')} 建议：{proposed.get('summary', '尚未形成修改建议')}。"
        "批准只授权这一个稳定 finding 和当前证据/方案 fingerprint；内容变化后批准自动失效。",
        1400,
    )


def remove_from_queue(state: dict[str, Any], finding_id: str) -> None:
    state["queue"] = [value for value in state["queue"] if value != finding_id]


def ensure_in_queue(state: dict[str, Any], finding_id: str, *, front: bool = False) -> None:
    remove_from_queue(state, finding_id)
    if front:
        state["queue"].insert(0, finding_id)
    else:
        state["queue"].append(finding_id)


def record_batch_decisions(args: argparse.Namespace) -> tuple[dict[str, Any], int]:
    state_path = args.state.resolve()
    try:
        selections = json.loads(args.selections)
        if not isinstance(selections, list) or not selections:
            raise ValueError("selections must be a non-empty JSON list")
    except (TypeError, ValueError, json.JSONDecodeError) as exc:
        return {"status": "invalid_request", "error": str(exc)}, 2
    try:
        with StateLock(state_path, args.lock_timeout):
            state, created = load_state(state_path)
            if created:
                return {"status": "not_initialized", "message": "尚未运行完整周检。"}, 2
            checked=[]
            for row in selections:
                if not isinstance(row, dict):
                    return {"status": "invalid_request", "error": "each selection must be an object"}, 2
                fid=str(row.get("finding_id") or "")
                finding=state["findings"].get(fid)
                if finding is None:
                    return {"status": "not_found", "finding_id": fid}, 2
                if finding.get("status") != "awaiting_decision":
                    return {"status": "invalid_state", "finding_id": fid, "current_status": finding.get("status")}, 2
                if row.get("expected_evidence_fingerprint") != finding.get("evidence_fingerprint"):
                    return {"status": "stale_fingerprint", "field": "evidence", "finding_id": fid}, 4
                if row.get("expected_proposal_fingerprint") != finding.get("proposal_fingerprint"):
                    return {"status": "stale_fingerprint", "field": "proposal", "finding_id": fid}, 4
                checked.append(finding)
            timestamp=now_iso()
            for finding in checked:
                finding["status"]="approved"
                finding["decision"]={
                    "value":"approved",
                    "reason_summary":compact_text(args.reason or "用户一次批准完整清单中的独立修改项"),
                    "evidence_fingerprint":finding["evidence_fingerprint"],
                    "proposal_fingerprint":finding.get("proposal_fingerprint"),
                    "recorded_at":timestamp,
                    "batch_reason":"batch_approval",
                }
                remove_from_queue(state,finding["id"])
            save_state(state_path,state)
            return {"status":"recorded","decision":"approved","approved_count":len(checked),"approved_finding_ids":[f["id"] for f in checked]},0
    except (StateError, LockConflict, OSError) as exc:
        return fatal_payload(exc.__class__.__name__, str(exc), state_path), 3


def record_decision_command(args: argparse.Namespace) -> tuple[dict[str, Any], int]:
    args = normalize_cli_fingerprints(args)
    state_path = args.state.resolve()
    skills_root = args.skills_root.resolve()
    try:
        revised = parse_proposal_json(args.revised_proposal_json)
    except ValueError as exc:
        return {"status": "invalid_request", "error": str(exc)}, 2
    try:
        with StateLock(state_path, args.lock_timeout):
            state, created = load_state(state_path)
            if created:
                return {"status": "not_initialized", "message": "尚未运行完整周检。"}, 2
            finding = state["findings"].get(args.finding_id)
            if finding is None:
                return {"status": "not_found", "finding_id": args.finding_id}, 2
            if args.expected_evidence_fingerprint != finding.get("evidence_fingerprint"):
                return {
                    "status": "stale_fingerprint",
                    "field": "evidence",
                    "finding_id": args.finding_id,
                }, 4
            if args.expected_proposal_fingerprint != finding.get("proposal_fingerprint"):
                return {
                    "status": "stale_fingerprint",
                    "field": "proposal",
                    "finding_id": args.finding_id,
                }, 4

            classification = args.classification
            if classification == "auto":
                classification = classify_answer(args.answer)
            timestamp = now_iso()
            status = finding.get("status")
            if classification == "explain":
                return {
                    "status": "explanation",
                    "finding_id": finding["id"],
                    "explanation": decision_explanation(finding),
                    "question": question_payload(finding),
                }, 0

            resolve_queued_facts = (
                status in {"deferred", "queued", "waiting_evidence"}
                and args.facts_outcome in {"close", "wait"}
            )
            # A scan-generated trigger hint is not an approved change proposal.
            # Closing a verified false positive must not consume review admission.
            subject = finding.get("subject")
            close_trigger_hint = (
                args.facts_outcome == "close"
                and args.classification == "auto"
                and classification not in {"approve", "reject"}
                and bool(compact_text(args.reason or args.answer))
                and revised is None
                and finding.get("kind") == "suspected_missed_use"
                and finding.get("source") == "usage"
                and (
                    finding.get("proposal") == proposal(
                        "补触发边界",
                        f"若真实使用习惯确认需要自动触发，则收紧或补充 {subject} 的 description，并补正反触发测试。",
                        [subject], skills=[subject],
                    )
                    or (finding.get("needs_facts") is False
                        and finding.get("proposal") == proposal(
                            "复核真实漏用",
                            f"{subject} 在相邻两个完整周均出现真实漏用；先核对是否为触发描述或执行遗漏，再形成修改建议。",
                            [subject], skills=[subject],
                        ))
                )
            )
            # Recovery is opt-in and bound to the original failed fact-closure
            # receipt. Never discard a material revision or an approval.
            correcting_facts_route = False
            receipt_path = args.misrouted_facts_receipt
            if receipt_path is not None:
                try:
                    rows = json.loads(receipt_path.read_text(encoding="utf-8-sig"))
                    expected_revision = copy.deepcopy(finding.get("proposal") or {})
                    adjustment = finding.get("requested_adjustment")
                    expected_revision["summary"] = compact_text(
                        f"{expected_revision.get('summary', finding.get('title', ''))}；按用户意见调整：{adjustment}",
                        1000,
                    )
                    correcting_facts_route = (
                        close_trigger_hint and status == "revising"
                        and bool(adjustment)
                        and finding.get("pending_revision") == expected_revision
                        and isinstance(rows, list)
                        and any(
                            isinstance(row, dict)
                            and row.get("finding_id") == finding["id"]
                            and row.get("evidence") == finding.get("evidence_fingerprint")
                            and row.get("reason") == adjustment
                            and row.get("exit_code") == 0
                            and isinstance(row.get("receipt"), dict)
                            and row["receipt"].get("status") == "revision_staged"
                            and row["receipt"].get("invalidated_batches") == []
                            and row["receipt"].get("next_question", {}).get("finding_id") == finding["id"]
                            and row["receipt"].get("next_question", {}).get("expected_proposal_fingerprint") == finding.get("proposal_fingerprint")
                            and row["receipt"].get("next_question", {}).get("expected_evidence_fingerprint") == finding.get("evidence_fingerprint")
                            and row["receipt"].get("next_question", {}).get("proposal") == expected_revision
                            for row in rows
                        )
                    )
                except (OSError, ValueError, TypeError):
                    correcting_facts_route = False
                if not correcting_facts_route:
                    return {"status": "invalid_state", "error": "receipt does not prove an unchanged misrouted fact closure"}, 2
            if close_trigger_hint and (status == "awaiting_decision" or correcting_facts_route):
                resolve_queued_facts = True
            # Legacy scan hints used needs_facts=False. Only untouched hints
            # without a user review or a matching current-evidence batch may
            # close. Historical batches for an older evidence/proposal/source
            # triple do not block factual resolution of a new observation.
            current_fingerprints = {
                "evidence_fingerprint": finding.get("evidence_fingerprint"),
                "proposal_fingerprint": finding.get("proposal_fingerprint"),
                "source_fingerprint": finding.get("source_fingerprint"),
            }

            def matches_current_fingerprints(snapshot: dict[str, Any]) -> bool:
                return all(
                    snapshot.get(key) == value
                    for key, value in current_fingerprints.items()
                )

            def history_snapshot_blocks(snapshot: dict[str, Any]) -> bool:
                has_blocking_record = (
                    snapshot.get("status") in {"approved", "execution_pending", "completed"}
                    or (snapshot.get("decision") or {}).get("value") == "approved"
                    or any(snapshot.get(key) is not None for key in (
                        "reviewed_proposal", "approval", "execution", "batch_id",
                        "pending_revision", "requested_adjustment",
                    ))
                )
                if not has_blocking_record:
                    return False
                if matches_current_fingerprints(snapshot):
                    return True
                # Fingerprint-less legacy records cannot be safely attributed to
                # an older observation. Keep the historical guard conservative.
                keys = ("evidence_fingerprint", "proposal_fingerprint", "source_fingerprint")
                if not all(key in snapshot for key in keys):
                    return True
                return False

            legacy_close_trigger_hint = (
                close_trigger_hint
                and finding.get("needs_facts") is False
                and finding.get("proposal_fingerprint") == fingerprint(finding["proposal"])
                and isinstance(finding.get("history", []), list)
                and all(
                    isinstance(entry, dict)
                    and isinstance(entry.get("previous", {}), dict)
                    and not any(
                        history_snapshot_blocks(snapshot)
                        for snapshot in (entry, entry.get("previous", {}))
                    )
                    for entry in finding.get("history", [])
                )
                and (status in {"deferred", "queued", "waiting_evidence", "awaiting_decision"}
                     or correcting_facts_route)
                and not any(finding.get(key) is not None for key in (
                    "reviewed_proposal", "decision", "approval", "batch_id",
                    "execution",
                ))
                and (correcting_facts_route or not any(
                    finding.get(key) is not None for key in ("pending_revision", "requested_adjustment")
                ))
                and not any(
                    item.get("finding_id") == finding["id"]
                    and (
                        matches_current_fingerprints(item)
                        or (
                            (
                                batch.get("status") in {"approved", "execution_pending", "completed", "success"}
                                or item.get("status") in {"approved", "execution_pending", "completed", "success"}
                            )
                            and not all(key in item for key in (
                                "evidence_fingerprint", "proposal_fingerprint", "source_fingerprint"
                            ))
                        )
                    )
                    for batch in state["batches"]
                    if isinstance(batch, dict)
                    for item in (batch.get("items") or [])
                    if isinstance(item, dict)
                )
            )
            if resolve_queued_facts and not (
                (finding.get("needs_facts") is True
                 and (
                     (finding.get("proposal") is None
                      and finding.get("proposal_fingerprint") is None)
                     or close_trigger_hint
                 ))
                or legacy_close_trigger_hint
            ):
                return {
                    "status": "invalid_state",
                    "error": "direct fact resolution requires a facts-only finding or closing an unchanged scan-generated trigger hint",
                }, 2

            if args.facts_outcome is not None and status != "facts" and not resolve_queued_facts:
                return {"status": "invalid_state", "error": "fact outcome cannot be routed to a proposal decision"}, 2

            if status == "facts" or resolve_queued_facts:
                if correcting_facts_route:
                    finding.setdefault("history", []).append({
                        "event": "misrouted_fact_closure_corrected",
                        "recorded_at": timestamp,
                        "receipt_path": str(receipt_path.resolve()),
                        "previous": {key: copy.deepcopy(finding.get(key)) for key in (
                            "status", "pending_revision", "requested_adjustment",
                            "evidence_fingerprint", "proposal_fingerprint", "source_fingerprint",
                        )},
                    })
                    finding.pop("pending_revision", None)
                    finding.pop("requested_adjustment", None)
                answer_summary = compact_text(args.reason or args.answer)
                if args.facts_outcome is None and classification in {"approve", "reject"}:
                    if classification == "approve" and finding.get("proposal_fingerprint") is None:
                        return {
                            "status": "invalid_state",
                            "error": "a finding without a proposal cannot be approved",
                        }, 2
                    finding["status"] = "approved" if classification == "approve" else "rejected"
                    finding["decision"] = {
                        "value": "approved" if classification == "approve" else "rejected",
                        "reason_summary": answer_summary,
                        "evidence_fingerprint": finding["evidence_fingerprint"],
                        "proposal_fingerprint": finding.get("proposal_fingerprint"),
                        "recorded_at": timestamp,
                    }
                    remove_from_queue(state, finding["id"])
                    save_state(state_path, state)
                    return {
                        "status": "recorded",
                        "finding_id": finding["id"],
                        "decision": finding["decision"]["value"],
                        "next_status": finding["status"],
                    }, 0
                facts = finding.setdefault("facts", [])
                facts.append({"answer_summary": answer_summary, "recorded_at": timestamp})
                outcome = args.facts_outcome
                if outcome is None and len(facts) >= max(1, fact_question_limit(finding)):
                    outcome = "wait"
                if outcome == "close":
                    finding["status"] = "closed"
                    finding["decision"] = {
                        "value": "closed_after_facts",
                        "reason_summary": answer_summary,
                        "recorded_at": timestamp,
                    }
                    remove_from_queue(state, finding["id"])
                elif outcome == "wait":
                    finding["status"] = "waiting_evidence"
                    finding["decision"] = {
                        "value": "waiting_for_new_evidence",
                        "reason_summary": answer_summary,
                        "recorded_at": timestamp,
                    }
                    remove_from_queue(state, finding["id"])
                elif outcome == "propose":
                    scan_baseline = copy.deepcopy(finding.get("scan_baseline") or {
                        key: finding.get(key) for key in (
                            "evidence_fingerprint", "proposal_fingerprint", "source_fingerprint"
                        )
                    })
                    if revised is not None:
                        finding["proposal"] = revised
                    previous_source = finding.get("source_fingerprint")
                    targets = (finding.get("proposal") or {}).get("targets", [])
                    finding["source_fingerprint"] = source_fingerprint(skills_root, targets)
                    if previous_source != finding["source_fingerprint"]:
                        finding.setdefault("history", []).append({
                            "event": "facts_proposal_source_bound",
                            "recorded_at": timestamp,
                            "previous_source_fingerprint": previous_source,
                            "source_fingerprint": finding["source_fingerprint"],
                            "targets": normalize_targets(targets),
                        })
                    finding["proposal_fingerprint"] = fingerprint(finding.get("proposal"))
                    finding["reviewed_proposal"] = {
                        "scan_baseline": scan_baseline,
                        "proposal_fingerprint": finding["proposal_fingerprint"],
                        "source_fingerprint": finding["source_fingerprint"],
                        "recorded_at": timestamp,
                    }
                    finding["status"] = "awaiting_decision"
                    ensure_in_queue(state, finding["id"])
                else:
                    finding["status"] = "facts"
                    ensure_in_queue(state, finding["id"], front=finding.get("severity") == "critical")
                save_state(state_path, state)
                return {
                    "status": "recorded",
                    "finding_id": finding["id"],
                    "next_status": finding["status"],
                    "fact_count": len(facts),
                }, 0

            if classification == "adjust":
                if status not in {
                    "awaiting_decision",
                    "queued",
                    "revising",
                    "retry_pending",
                    "approved",
                    "execution_pending",
                }:
                    return {
                        "status": "invalid_state",
                        "finding_id": finding["id"],
                        "finding_status": status,
                    }, 2
                invalidated = invalidate_batches_for_finding(
                    state,
                    finding["id"],
                    "user requested a material proposal adjustment",
                )
                finding.pop("decision", None)
                finding["status"] = "revising"
                finding["requested_adjustment"] = compact_text(args.reason or args.answer)
                if revised is None:
                    revised = copy.deepcopy(finding.get("proposal") or {})
                    revised["summary"] = compact_text(
                        f"{revised.get('summary', finding.get('title', ''))}；按用户意见调整："
                        f"{finding['requested_adjustment']}",
                        1000,
                    )
                finding["pending_revision"] = revised
                ensure_in_queue(state, finding["id"], front=finding.get("severity") == "critical")
                save_state(state_path, state)
                return {
                    "status": "revision_staged",
                    "finding_id": finding["id"],
                    "invalidated_batches": invalidated,
                    "proposal_fingerprint_unchanged_until_approval": True,
                    "next_question": question_payload(finding),
                }, 0

            if status not in {"awaiting_decision", "queued", "revising", "retry_pending"}:
                return {
                    "status": "invalid_state",
                    "finding_id": finding["id"],
                    "finding_status": status,
                }, 2

            if classification not in {"approve", "reject"}:
                return {"status": "invalid_request", "error": "unsupported classification"}, 2

            retry_baseline: dict[str, Any] | None = None
            if classification == "approve" and status == "retry_pending":
                retry_baseline, retry_error = advance_retry_source_baseline(
                    state,
                    finding,
                    skills_root,
                    event="retry_source_baseline_advanced",
                    timestamp=timestamp,
                )
                if retry_error:
                    return {
                        "status": "blocked_retry_source_drift",
                        "finding_id": finding["id"],
                        "reason": retry_error,
                    }, 4

            if classification == "approve":
                if status == "revising":
                    pending = finding.pop("pending_revision", None)
                    if not pending:
                        return {"status": "invalid_state", "error": "no pending revision"}, 2
                    scan_baseline = copy.deepcopy(finding.get("scan_baseline") or {
                        key: finding.get(key) for key in (
                            "evidence_fingerprint", "proposal_fingerprint", "source_fingerprint"
                        )
                    })
                    finding["proposal"] = pending
                    finding["proposal_fingerprint"] = fingerprint(pending)
                    previous_source = finding.get("source_fingerprint")
                    finding["source_fingerprint"] = source_fingerprint(skills_root, pending.get("targets", []))
                    finding["reviewed_proposal"] = {
                        "scan_baseline": scan_baseline,
                        "proposal_fingerprint": finding["proposal_fingerprint"],
                        "source_fingerprint": finding["source_fingerprint"],
                        "recorded_at": timestamp,
                    }
                    finding.setdefault("history", []).append({
                        "event": "revision_proposal_source_bound", "recorded_at": timestamp,
                        "previous_source_fingerprint": previous_source,
                        "source_fingerprint": finding["source_fingerprint"],
                        "targets": normalize_targets(pending.get("targets", [])),
                    })
                finding["status"] = "approved"
                finding["decision"] = {
                    "value": "approved",
                    "reason_summary": compact_text(args.reason or args.answer),
                    "evidence_fingerprint": finding["evidence_fingerprint"],
                    "proposal_fingerprint": finding["proposal_fingerprint"],
                    "recorded_at": timestamp,
                }
                if retry_baseline is not None:
                    finding["decision"]["source_fingerprint"] = retry_baseline[
                        "source_fingerprint"
                    ]
            else:
                finding.pop("pending_revision", None)
                finding["status"] = "rejected"
                finding["decision"] = {
                    "value": "rejected",
                    "reason_summary": compact_text(args.reason or args.answer),
                    "evidence_fingerprint": finding["evidence_fingerprint"],
                    "proposal_fingerprint": finding.get("proposal_fingerprint"),
                    "recorded_at": timestamp,
                }
            remove_from_queue(state, finding["id"])
            save_state(state_path, state)
            response = {
                "status": "recorded",
                "finding_id": finding["id"],
                "decision": finding["decision"]["value"],
                "next_status": finding["status"],
            }
            if retry_baseline is not None:
                response["retry_source_rebased"] = retry_baseline["changed"]
                response["invalidated_batches"] = retry_baseline["invalidated_batches"]
            return response, 0
    except (StateError, LockConflict, OSError) as exc:
        return fatal_payload(exc.__class__.__name__, str(exc), state_path), 3


def sync_helper_fingerprint(path: Path) -> str:
    components = [path, path.with_name("CcSwitchSkillSync.psm1")]
    rows = []
    for component in components:
        if component.is_file():
            rows.append({"name": component.name, "sha256": file_sha256(component)})
        else:
            rows.append({"name": component.name, "status": "missing"})
    return fingerprint(rows)


def targets_overlap(left: Iterable[str], right: Iterable[str]) -> bool:
    left_values = normalize_targets(left)
    right_values = normalize_targets(right)
    for first in left_values:
        for second in right_values:
            if first == second or first.startswith(second + "/") or second.startswith(first + "/"):
                return True
    return False


def batch_fingerprint(items: list[dict[str, Any]]) -> str:
    return fingerprint(
        [
            {
                "finding_id": item["finding_id"],
                "evidence_fingerprint": item["evidence_fingerprint"],
                "proposal_fingerprint": item["proposal_fingerprint"],
                "source_fingerprint": item["source_fingerprint"],
            }
            for item in items
        ]
    )


def build_batch_items(
    findings: list[dict[str, Any]], *, preserve_order: bool = False
) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    ordered = findings if preserve_order else sorted(
        findings, key=lambda item: (item.get("first_seen", ""), item["id"])
    )
    for finding in ordered:
        proposed = finding.get("proposal") or {}
        explicit_dependencies = list(proposed.get("dependencies", []))
        overlap_dependencies = [
            item["finding_id"]
            for item in items
            if targets_overlap(item.get("targets", []), proposed.get("targets", []))
        ]
        items.append(
            {
                "finding_id": finding["id"],
                "title": finding["title"],
                "evidence_fingerprint": finding["evidence_fingerprint"],
                "proposal_fingerprint": finding["proposal_fingerprint"],
                "source_fingerprint": finding["source_fingerprint"],
                "targets": list(proposed.get("targets", [])),
                "skills": list(proposed.get("skills", [])),
                "requires_runtime_sync": bool(proposed.get("requires_runtime_sync", True)),
                "candidate_workspace": proposed.get("candidate_workspace"),
                "blocked_by": sorted(set(explicit_dependencies + overlap_dependencies)),
                "status": "pending",
            }
        )
    return items


def find_batch(state: dict[str, Any], batch_id: str) -> dict[str, Any] | None:
    return next((batch for batch in state["batches"] if batch.get("id") == batch_id), None)


def execution_confirmation_payload(
    state: dict[str, Any], batch: dict[str, Any]
) -> dict[str, Any]:
    summaries = [
        state["findings"].get(item["finding_id"], {}).get("proposal", {}).get("summary", "")
        for item in batch["items"]
    ]
    return {
        "status": "execution_confirmation",
        "batch_id": batch["id"],
        "batch_fingerprint": batch["batch_fingerprint"],
        "approved_count": len(batch["items"]),
        "approved_changes": summaries,
        "question": "以上逐项批准的修改是否现在统一执行？",
        "choices": ["批准", "不批准", "解释一下"],
    }


def unique_batch_id(state: dict[str, Any], base: str) -> str:
    used = {str(batch.get("id")) for batch in state["batches"]}
    if base not in used:
        return base
    counter = 2
    while f"{base}-{counter}" in used:
        counter += 1
    return f"{base}-{counter}"


def prepare_selected_execution(
    args: argparse.Namespace, state: dict[str, Any], state_path: Path,
    skills_root: Path, helper_path: Path,
) -> tuple[dict[str, Any], int]:
    """Validate an exact selection without changing unrelated findings or queues."""
    selected_ids = set(args.finding_id)
    selected = []
    for finding_id in sorted(selected_ids):
        finding = state["findings"].get(finding_id)
        if not finding or finding.get("status") != "approved":
            return {"status": "invalid_selection", "finding_id": finding_id,
                    "reason": "selected finding must be approved"}, 2
        decision = finding.get("decision") or {}
        proposed = finding.get("proposal")
        if (not proposed or decision.get("value") != "approved"
                or any(decision.get(field) != finding.get(field)
                       for field in ("evidence_fingerprint", "proposal_fingerprint"))
                or fingerprint(proposed) != finding.get("proposal_fingerprint")
                or outside_root_targets(skills_root, proposed.get("targets", []))
                or source_fingerprint(skills_root, proposed.get("targets", []))
                != finding.get("source_fingerprint")):
            return {"status": "stale_fingerprint", "finding_id": finding_id,
                    "field": "selection"}, 4
        selected.append(finding)

    # Topological order precedes overlap serialization, avoiding reverse dependencies.
    ordered = []
    remaining = list(selected)
    while remaining:
        ready = []
        for finding in remaining:
            dependencies = (finding.get("proposal") or {}).get("dependencies", [])
            unavailable = [dependency for dependency in dependencies
                           if dependency not in selected_ids
                           and state["findings"].get(dependency, {}).get("status") != "completed"]
            if unavailable:
                return {"status": "blocked_dependency", "finding_id": finding["id"],
                        "unavailable_dependencies": unavailable}, 2
            if not any(dependency in {item["id"] for item in remaining}
                       for dependency in dependencies):
                ready.append(finding)
        if not ready:
            return {"status": "blocked_dependency", "reason": "cyclic selected dependencies"}, 2
        for finding in ready:
            ordered.append(finding)
            remaining.remove(finding)
    items = build_batch_items(ordered, preserve_order=True)
    identity = batch_fingerprint(items)
    existing = None
    for batch in state["batches"]:
        if batch.get("status") not in ACTIVE_BATCH_STATUSES:
            continue
        batch_ids = {item["finding_id"] for item in batch["items"]}
        if (batch.get("status") == "awaiting_confirmation" and batch_ids == selected_ids
                and batch.get("batch_fingerprint") == identity):
            existing = batch
            continue
        if batch_ids & selected_ids or any(
            targets_overlap(item.get("targets", []), other.get("targets", []))
            for item in items for other in batch["items"]
        ):
            return {"status": "blocked_batch_conflict", "batch_id": batch["id"]}, 2
    if existing is None:
        helper_identity = sync_helper_fingerprint(helper_path)
        existing = {
            "id": unique_batch_id(state, f"batch-{args.date}-{identity[:12]}-{helper_identity[:8]}"),
            "date": args.date, "created_at": now_iso(), "status": "awaiting_confirmation",
            "batch_fingerprint": identity, "sync_helper_fingerprint": helper_identity,
            "items": items,
        }
        state["batches"].append(existing)
        save_state(state_path, state)
    payload = execution_confirmation_payload(state, existing)
    payload["selected_finding_ids"] = [item["finding_id"] for item in existing["items"]]
    return payload, 0


def prepare_execution_command(args: argparse.Namespace) -> tuple[dict[str, Any], int]:
    args = normalize_cli_fingerprints(args)
    state_path = args.state.resolve()
    skills_root = args.skills_root.resolve()
    helper_path = args.sync_helper.resolve()
    if args.finding_id and args.decision != "ask":
        return {"status": "invalid_request",
                "error": "--finding-id is only supported with --decision ask; approve by batch identity"}, 2
    if args.decision != "ask" and (
        not args.batch_id or not args.expected_batch_fingerprint
    ):
        return {
            "status": "invalid_request",
            "error": (
                "--batch-id and --expected-batch-fingerprint are required "
                "when --decision is not ask"
            ),
        }, 2
    try:
        with StateLock(state_path, args.lock_timeout):
            state, created = load_state(state_path)
            if created:
                return {"status": "not_initialized", "message": "尚未运行完整周检。"}, 2

            if args.decision == "ask":
                if args.finding_id:
                    return prepare_selected_execution(args, state, state_path, skills_root, helper_path)
                recovered_retry_ids = recover_legacy_retry_source_baselines(
                    state, skills_root
                )
                recovered_drift_ids = recover_blocked_source_baselines(
                    state, skills_root, args.reports_root.resolve(), args.date
                )
                unresolved = [
                    finding_id
                    for finding_id in state["queue"]
                    if state["findings"].get(finding_id, {}).get("status") in PENDING_STATUSES
                ]
                if unresolved:
                    return {
                        "status": "questions_pending",
                        "pending_count": len(unresolved),
                        "next_finding_id": unresolved[0],
                    }, 2
                awaiting = next(
                    (
                        batch
                        for batch in reversed(state["batches"])
                        if batch.get("status") == "awaiting_confirmation"
                    ),
                    None,
                )
                if awaiting is not None:
                    return execution_confirmation_payload(state, awaiting), 0
                approved = pending_approved_findings(state)
                if not approved:
                    return {
                        "status": "empty",
                        "message": "本周没有需要决定的修改。",
                    }, 0
                items = build_batch_items(approved)
                identity = batch_fingerprint(items)
                existing = next(
                    (
                        batch
                        for batch in state["batches"]
                        if batch.get("status") == "awaiting_confirmation"
                        and batch.get("batch_fingerprint") == identity
                    ),
                    None,
                )
                if existing is None:
                    helper_identity = sync_helper_fingerprint(helper_path)
                    batch_id = unique_batch_id(
                        state,
                        f"batch-{args.date}-{identity[:12]}-{helper_identity[:8]}",
                    )
                    existing = {
                        "id": batch_id,
                        "date": args.date,
                        "created_at": now_iso(),
                        "status": "awaiting_confirmation",
                        "batch_fingerprint": identity,
                        "sync_helper_fingerprint": helper_identity,
                        "items": items,
                    }
                    state["batches"].append(existing)
                    save_state(state_path, state)
                payload = execution_confirmation_payload(state, existing)
                if recovered_retry_ids:
                    payload["recovered_retry_finding_ids"] = recovered_retry_ids
                if recovered_drift_ids:
                    payload["recovered_source_drift_finding_ids"] = recovered_drift_ids
                return payload, 0

            if not args.batch_id:
                return {"status": "invalid_request", "error": "--batch-id is required"}, 2
            batch = find_batch(state, args.batch_id)
            if batch is None:
                return {"status": "not_found", "batch_id": args.batch_id}, 2
            if batch.get("status") != "awaiting_confirmation":
                return {
                    "status": "invalid_state",
                    "batch_id": args.batch_id,
                    "batch_status": batch.get("status"),
                }, 2
            if args.expected_batch_fingerprint != batch.get("batch_fingerprint"):
                return {"status": "stale_fingerprint", "field": "batch"}, 4

            if args.decision == "reject":
                batch["status"] = "cancelled"
                batch["decided_at"] = now_iso()
                for item in batch["items"]:
                    finding = state["findings"].get(item["finding_id"])
                    if finding and finding.get("status") == "approved":
                        finding["status"] = "execution_declined"
                save_state(state_path, state)
                return {"status": "execution_declined", "batch_id": batch["id"]}, 0
            if args.decision == "explain":
                return {
                    "status": "explanation",
                    "batch_id": batch["id"],
                    "batch_fingerprint": batch["batch_fingerprint"],
                    "explanation": (
                        "这次确认只覆盖已逐项批准且 fingerprint 未变化的修改。执行仍会逐项隔离、复测、"
                        "精确暂存、提交、推送和定向同步；单项失败不会带动无依赖项失败。"
                    ),
                    "question": "以上逐项批准的修改是否现在统一执行？",
                    "choices": ["批准", "不批准", "解释一下"],
                }, 0
            if args.decision != "approve":
                return {"status": "invalid_request", "error": "unsupported execution decision"}, 2

            current_helper = sync_helper_fingerprint(helper_path)
            if current_helper != batch.get("sync_helper_fingerprint"):
                batch["status"] = "stale"
                batch["stale_reason"] = "sync helper identity changed"
                batch["stale_at"] = now_iso()
                for item in batch["items"]:
                    finding = state["findings"].get(item["finding_id"])
                    if finding:
                        finding["status"] = "approved"
                save_state(state_path, state)
                return {
                    "status": "blocked_helper_drift",
                    "batch_id": batch["id"],
                }, 4

            drifted: list[str] = []
            for item in batch["items"]:
                finding = state["findings"].get(item["finding_id"])
                if not finding:
                    drifted.append(item["finding_id"])
                    item["status"] = "blocked_drift"
                    continue
                outside_targets = outside_root_targets(skills_root, item.get("targets", []))
                current_source = source_fingerprint(skills_root, item.get("targets", []))
                if item.get("source_fingerprint") != current_source and not outside_targets:
                    proven = verified_release_source_fingerprint(
                        skills_root, args.reports_root.resolve(), args.date, item.get("targets", [])
                    )
                    if proven is not None:
                        item["source_fingerprint"] = proven
                        finding["source_fingerprint"] = proven
                if (
                    outside_targets
                    or item["evidence_fingerprint"] != finding.get("evidence_fingerprint")
                    or item["proposal_fingerprint"] != finding.get("proposal_fingerprint")
                    or item["source_fingerprint"]
                    != current_source
                ):
                    drifted.append(item["finding_id"])
                    item["status"] = "blocked_drift"
                    if outside_targets:
                        item["blocked_reason"] = "target resolves outside skills root"
                    finding["status"] = "waiting_evidence"
                    continue
                finding["status"] = "execution_pending"

            dependency_blocked: list[str] = []
            for item in batch["items"]:
                if item.get("status") != "pending":
                    continue
                unavailable = []
                for dependency in item.get("blocked_by", []):
                    dependency_item = batch_item(batch, dependency)
                    if dependency_item is not None:
                        if dependency_item.get("status") in {
                            "blocked_drift",
                            "blocked_dependency",
                            "failed",
                        }:
                            unavailable.append(dependency)
                        continue
                    dependency_finding = state["findings"].get(dependency)
                    if not dependency_finding or dependency_finding.get("status") != "completed":
                        unavailable.append(dependency)
                if unavailable:
                    item["status"] = "blocked_dependency"
                    item["unavailable_dependencies"] = unavailable
                    dependency_blocked.append(item["finding_id"])
            ready_items = [item for item in batch["items"] if item.get("status") == "pending"]
            if not ready_items and not dependency_blocked:
                batch["status"] = "blocked"
                batch["decided_at"] = now_iso()
                save_state(state_path, state)
                return {
                    "status": "blocked_source_drift",
                    "batch_id": batch["id"],
                    "drifted_finding_ids": drifted,
                }, 4
            batch["status"] = "ready"
            batch["decided_at"] = now_iso()
            batch["execution_root"] = relative_report_ref(
                args.reports_root.resolve() / args.date / "execution-candidates" / batch["id"],
                args.reports_root.resolve(),
            )
            save_state(state_path, state)
            return {
                "status": "ready",
                "batch_id": batch["id"],
                "items": ready_items,
                "drifted_finding_ids": drifted,
                "dependency_blocked_finding_ids": dependency_blocked,
                "execution_root": batch["execution_root"],
            }, 0
    except (StateError, LockConflict, OSError) as exc:
        return fatal_payload(exc.__class__.__name__, str(exc), state_path), 3


def batch_item(batch: dict[str, Any], finding_id: str) -> dict[str, Any] | None:
    return next(
        (item for item in batch.get("items", []) if item.get("finding_id") == finding_id), None
    )


def refresh_batch_status(batch: dict[str, Any]) -> None:
    statuses = {item.get("status") for item in batch.get("items", [])}
    if statuses and statuses <= {"success", "resolved_no_publication", "blocked_drift"}:
        batch["status"] = "partial_blocked" if "blocked_drift" in statuses else "completed"
    elif "failed" in statuses or "blocked_dependency" in statuses:
        batch["status"] = "partial_failed"
    elif statuses <= {"success"}:
        batch["status"] = "completed"
    else:
        batch["status"] = "ready"


def missing_observation_recovery_error(
    args: argparse.Namespace, batch: dict[str, Any], item: dict[str, Any], finding: dict[str, Any]
) -> str | None:
    if not (
        batch.get("status") == "stale"
        and batch.get("stale_reason") == "finding no longer appears in the latest scan"
        and batch.get("decided_at") and batch.get("execution_root")
        and all(other is item or other.get("status") == "success" for other in batch.get("items", []))
        and finding.get("status") == "resolved"
        and item.get("status") == "pending"
        and not finding_changed(item, finding)
        and finding.get("decision", {}).get("value") == "approved"
        and finding.get("decision", {}).get("evidence_fingerprint") == item.get("evidence_fingerprint")
        and finding.get("decision", {}).get("proposal_fingerprint") == item.get("proposal_fingerprint")
        and not finding.get("execution") and not item.get("execution")
        and args.outcome == "success"
        and args.commit == args.remote_sha
        and SHA40_PATTERN.fullmatch(args.remote_sha or "")
    ):
        return "recovery requires the unchanged authorized item invalidated only by observation disappearance"
    skills = sorted(set(item.get("skills", [])))
    receipt_scope = None
    receipt_manifests = None
    for option, verify_only in (("sync_receipt", False), ("verify_receipt", True)):
        path = getattr(args, option, None)
        if path is None:
            return "recovery requires both sync and VerifyOnly receipts"
        expected_hash = getattr(args, f"expected_{option}_sha256", None)
        try:
            raw = path.read_bytes()
            if not isinstance(expected_hash, str) or not re.fullmatch(r"[0-9a-f]{64}", expected_hash):
                return f"invalid {option} fingerprint"
            if hashlib.sha256(raw).hexdigest() != expected_hash:
                return f"{option} fingerprint mismatch"
            encoding = "utf-16" if raw.startswith((b"\xff\xfe", b"\xfe\xff")) else "utf-8-sig"
            receipt = json.loads(raw.decode(encoding))
        except (OSError, UnicodeError, ValueError):
            return f"invalid {option}"
        if not isinstance(receipt, dict):
            return f"invalid {option}"
        if not (
            isinstance(receipt.get("source"), dict)
            and isinstance(receipt.get("source", {}).get("changed_skills"), list)
            and isinstance(receipt.get("cc_switch_metadata"), dict)
            and isinstance(receipt.get("background", {}), dict)
            and isinstance(receipt.get("skills"), list)
            and all(
                isinstance(row, dict) and isinstance(row.get("name"), str)
                and isinstance(row.get("layers"), dict)
                and all(isinstance(row["layers"].get(name), dict)
                        for name in ("source", "cc_switch", "claude", "codex"))
                for row in receipt.get("skills", [])
            )
        ):
            return f"invalid {option} structure"
        current_scope = (
            receipt.get("source", {}).get("source_root"),
            receipt.get("allow_historical_commit"), receipt.get("expected_base_commit"),
            receipt.get("expected_runtime_local_files"),
        )
        if not current_scope[0] or (receipt_scope is not None and current_scope != receipt_scope):
            return "sync and VerifyOnly parameters differ"
        receipt_scope = current_scope
        if not verify_only and receipt.get("non_target_unchanged") is not True:
            no_op = (
                not receipt.get("background", {}).get("processed_skills")
                and all(row.get("action") == "already_current" for row in receipt.get("skills", []))
            )
            if not no_op:
                return "sync receipt does not confirm non-target content unchanged"
        if not (
            receipt.get("ok") is True and receipt.get("exit_code") == 0
            and receipt.get("status") == "runtime_active"
            and receipt.get("verify_only") is verify_only
            and receipt.get("expected_remote_commit") == args.remote_sha
            and receipt.get("source", {}).get("release_commit") == args.remote_sha
            and sorted(receipt.get("source", {}).get("changed_skills", [])) == skills
            and receipt.get("cc_switch_metadata", {}).get("valid") is True
            and not receipt.get("cc_switch_metadata", {}).get("issues")
            and not receipt.get("errors")
        ):
            return f"{option} does not verify the exact release"
        rows = receipt.get("skills", [])
        if sorted(row.get("name", "") for row in rows) != skills:
            return f"{option} Skill set mismatch"
        manifests = sorted(
            (row.get("name"), row.get("layers", {}).get("source", {}).get("manifest_sha256"),
             row.get("layers", {}).get("source", {}).get("file_count"))
            for row in rows
        )
        if receipt_manifests is not None and manifests != receipt_manifests:
            return "sync and VerifyOnly file manifests differ"
        receipt_manifests = manifests
        for row in rows:
            layers = row.get("layers", {})
            source = layers.get("source", {})
            if row.get("verified") is not True or not source.get("manifest_sha256"):
                return f"{option} missing file verification"
            for name in ("source", "cc_switch", "claude", "codex"):
                layer = layers.get(name, {})
                if not (
                    layer.get("exists") is True and layer.get("equal_to_source") is True
                    and layer.get("manifest_sha256") == source.get("manifest_sha256")
                    and layer.get("file_count") == source.get("file_count")
                    and not any(layer.get(key) for key in ("missing", "extra", "hash_mismatch"))
                ):
                    return f"{option} incomplete runtime layers"
    return None


def record_execution_command(args: argparse.Namespace) -> tuple[dict[str, Any], int]:
    args = normalize_cli_fingerprints(args)
    state_path = args.state.resolve()
    try:
        with StateLock(state_path, args.lock_timeout):
            state, created = load_state(state_path)
            if created:
                return {"status": "not_initialized", "message": "尚未运行完整周检。"}, 2
            batch = find_batch(state, args.batch_id)
            if batch is None:
                return {"status": "not_found", "batch_id": args.batch_id}, 2
            recovering = bool(getattr(args, "recover_missing_observation", False))
            if batch.get("status") not in {"ready", "partial_failed"} and not recovering:
                return {
                    "status": "invalid_state",
                    "batch_status": batch.get("status"),
                }, 2
            item = batch_item(batch, args.finding_id)
            finding = state["findings"].get(args.finding_id)
            if item is None or finding is None:
                return {"status": "not_found", "finding_id": args.finding_id}, 2
            if recovering:
                recovery_error = missing_observation_recovery_error(args, batch, item, finding)
                if recovery_error:
                    return {"status": "recovery_refused", "error": recovery_error}, 4
            if args.expected_proposal_fingerprint != item.get("proposal_fingerprint"):
                return {"status": "stale_fingerprint", "field": "proposal"}, 4
            if item.get("status") not in {"pending", "blocked_dependency", "failed"}:
                return {"status": "invalid_state", "item_status": item.get("status")}, 2
            unmet = []
            for dependency in item.get("blocked_by", []):
                dependency_item = batch_item(batch, dependency)
                if dependency_item is not None:
                    dependency_finding = state["findings"].get(dependency)
                    if dependency_item.get("status") != "success" and (
                        not dependency_finding
                        or dependency_finding.get("status") != "completed"
                    ):
                        unmet.append(dependency)
                    continue
                dependency_finding = state["findings"].get(dependency)
                if not dependency_finding or dependency_finding.get("status") != "completed":
                    unmet.append(dependency)
            if args.outcome == "success" and unmet:
                return {
                    "status": "blocked_dependency",
                    "finding_id": args.finding_id,
                    "blocked_by": unmet,
                }, 4
            if args.outcome == "success" and item.get("requires_runtime_sync"):
                remote_sha = (args.remote_sha or "").lower()
                expected_skills = sorted(set(item.get("skills", [])))
                actual_skills = sorted(set(args.synced_skill or []))
                if not SHA40_PATTERN.fullmatch(remote_sha):
                    return {
                        "status": "invalid_request",
                        "error": "success requires a 40-character hexadecimal remote SHA",
                    }, 2
                if args.sync_status != "verified":
                    return {
                        "status": "invalid_request",
                        "error": "runtime-syncing success requires sync_status=verified",
                    }, 2
                if expected_skills != actual_skills:
                    return {
                        "status": "invalid_request",
                        "error": "synced Skill set does not match the frozen batch item",
                        "expected_skills": expected_skills,
                        "actual_skills": actual_skills,
                    }, 2

            timestamp = now_iso()
            execution = {
                "outcome": args.outcome,
                "details": compact_text(args.details),
                "commit": compact_text(args.commit or "", 80),
                "remote_sha": (args.remote_sha or "").lower() or None,
                "sync_status": args.sync_status,
                "recorded_at": timestamp,
            }
            if recovering:
                execution["recovery"] = {
                    "reason": batch["stale_reason"],
                    "sync_receipt_sha256": hashlib.sha256(args.sync_receipt.read_bytes()).hexdigest(),
                    "verify_receipt_sha256": hashlib.sha256(args.verify_receipt.read_bytes()).hexdigest(),
                }
            finding["execution"] = execution
            item["execution"] = execution
            if args.outcome == "success":
                item["status"] = "success"
                item.pop("unavailable_dependencies", None)
                finding["status"] = "completed"
                finding["completed_at"] = timestamp
            elif args.outcome == "failed":
                item["status"] = "failed"
                finding["status"] = "retry_pending"
                ensure_in_queue(state, finding["id"], front=False)
                for dependent in batch.get("items", []):
                    if finding["id"] not in dependent.get("blocked_by", []):
                        continue
                    if dependent.get("status") != "pending":
                        continue
                    dependent["status"] = "blocked_dependency"
                    dependent_finding = state["findings"].get(dependent["finding_id"])
                    if dependent_finding:
                        dependent_finding["status"] = "approved"
            else:
                item["status"] = "blocked_drift"
                finding["status"] = "waiting_evidence"
            refresh_batch_status(batch)
            save_state(state_path, state)
            return {
                "status": "recorded",
                "batch_id": batch["id"],
                "batch_status": batch["status"],
                "finding_id": finding["id"],
                "finding_status": finding["status"],
            }, 0
    except (StateError, LockConflict, OSError) as exc:
        return fatal_payload(exc.__class__.__name__, str(exc), state_path), 3


def render_plain(payload: dict[str, Any]) -> str:
    status = payload.get("status")
    if status == "empty":
        return str(payload.get("message") or "本周没有需要决定的修改。")
    if status == "question":
        proposed = payload.get("proposal") or {}
        lines = [
            f"[{payload.get('severity', 'unknown')}] {payload.get('title', '')}",
            f"证据：{payload.get('evidence', '')}",
        ]
        if proposed.get("summary"):
            lines.append(f"建议：{proposed['summary']}")
        lines.extend(
            [
                str(payload.get("question") or ""),
                "可直接说明事实或调整意见，也可回复“" + "”或“".join(payload["choices"]) + "”。",
            ]
        )
        return "\n".join(lines)
    if status == "execution_confirmation":
        changes = [
            f"{index}. {summary}"
            for index, summary in enumerate(payload.get("approved_changes", []), start=1)
        ]
        return "\n".join(
            [
                "已批准的修改目的：",
                *changes,
                str(payload.get("question") or ""),
                "可回复：批准 / 不批准 / 解释一下。",
            ]
        )
    if status == "explanation":
        question = payload.get("question")
        lines = [str(payload.get("explanation") or "")]
        if isinstance(question, dict):
            lines.append(str(question.get("question") or ""))
        elif question:
            lines.append(str(question))
        return "\n".join(line for line in lines if line)
    if payload.get("message"):
        return str(payload["message"])
    if status == "scanned":
        return (
            f"周检扫描完成：complete={payload.get('complete')}; "
            f"report={payload.get('scan_report')}"
        )
    if status == "blocked" and isinstance(payload.get("fatal_finding"), dict):
        finding = payload["fatal_finding"]
        return f"{finding.get('title')}：{finding.get('detail')}"
    return json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True)


def main(argv: list[str] | None = None) -> int:
    import successor_reconciliation
    import mirror_resolution
    args = parse_args(argv)
    handlers = {
        "scan": scan_command,
        "next-question": next_question_command,
        "record-decision": record_decision_command,
        "approve-batch": record_batch_decisions,
        "prepare-execution": prepare_execution_command,
        "record-execution": record_execution_command,
        "reconcile-execution": lambda args: successor_reconciliation.record(args, sys.modules[__name__]),
        "resolve-mirror-diagnostic": lambda args: mirror_resolution.record(args, sys.modules[__name__]),
    }
    payload, exit_code = handlers[args.command](args)
    if args.json:
        print(json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True))
    else:
        print(render_plain(payload))
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())

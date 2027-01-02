#!/usr/bin/env python3
from __future__ import annotations

import argparse
import base64
import copy
import hashlib
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import tomllib
from collections import Counter
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath
from typing import Any


ALLOWED_SKILL_STATUSES = {"confirmed", "none", "localized"}
ALLOWED_DISPOSITIONS = {"rejected", "no-impact"}
ALWAYS_IGNORED_NAMES = {
    "changelog",
    "changelog.md",
}
VERSION_FILE_NAMES = {"version", "version.txt", "version.md"}
STRUCTURED_VERSION_FILES = {"manifest.json", "package-lock.json", "package.json", "pyproject.toml"}
SHA_PATTERN = re.compile(r"^[0-9a-f]{40}$")
SHA256_PATTERN = re.compile(r"^[0-9a-f]{64}$")
SUCCESSFUL_MIRROR_REFRESH_STATUSES = frozenset(
    {"initialized", "synced", "already_up_to_date"}
)
DIAGNOSTIC_STATUSES = frozenset(
    {
        "source_validation_failed",
        "source_check_failed",
        "mirror_missing",
        "mirror_error",
        "mirror_blocked",
        "blocked_missing_git_dir",
        "git_dir_mismatch",
        "tracked_diff_failed",
        "dirty_mirror",
        "branch_mismatch",
        "stable_tag_mismatch",
        "origin_mismatch",
        "baseline_unavailable",
        "non_fast_forward",
        "diff_failed",
        "upstream_removed_or_moved",
        "license_review_required",
    }
)
CHECK_ERROR_STATUSES = DIAGNOSTIC_STATUSES - {"license_review_required"}
FINALIZED_CANDIDATE_FILES = (
    "review-context.json",
    "candidate.patch",
    "benefit-assessment.md",
    "test-report.md",
    "upstream.diff",
)
REQUIRED_REVIEW_EVIDENCE = frozenset(
    {"benefit-assessment.md", "test-report.md", "upstream.diff"}
)
REQUIRED_REVIEW_GATES = frozenset(
    {"benefit_confirmed", "tests_passed", "license_ok", "risk_reviewed"}
)


@dataclass(frozen=True)
class SourceRecord:
    id: str
    mirror_id: str
    repo_url: str
    upstream_path: str
    skill_entry_path: str
    accepted_upstream_path: str
    path_migration_commit: str
    path_migration_evidence: tuple[str, ...]
    accepted_commit: str
    license: str
    baseline_kind: str
    update_policy: str
    tracked_paths: tuple[str, ...]
    license_paths: tuple[str, ...]
    evidence: tuple[str, ...]
    evidence_files: tuple[str, ...]
    adopted: tuple[str, ...]
    excluded: tuple[str, ...]
    accepted_local_digest: str = ""
    accepted_at: str = ""
    accepted_skill_entry_path: str = ""


@dataclass(frozen=True)
class SkillRecord:
    name: str
    status: str
    last_discovery_date: str
    last_review_date: str
    notes: str
    sources: tuple[SourceRecord, ...]


@dataclass(frozen=True)
class MirrorRecord:
    id: str
    repo_url: str
    branch: str
    local_path: Path
    exposure_policy: str
    git_dir_path: Path | None = None
    tracking: str = "branch"


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Maintain reviewed upstream sources for local skills.")
    subparsers = parser.add_subparsers(dest="command", required=True)

    def add_common(sub: argparse.ArgumentParser) -> None:
        sub.add_argument("--registry", required=True, type=Path)
        sub.add_argument("--mirrors-registry", required=True, type=Path)
        sub.add_argument("--skills-root", required=True, type=Path)

    validate = subparsers.add_parser("validate", help="Validate source coverage and mirror references.")
    add_common(validate)
    validate.add_argument("--skill", help="Validate only one registered local skill and its sources.")
    validate.add_argument("--require-rendered", action="store_true")
    validate.add_argument("--json", action="store_true")

    render = subparsers.add_parser("render", help="Render per-skill upstream source references.")
    add_common(render)
    render.add_argument("--skill", help="Render only one registered local skill.")
    render.add_argument("--check", action="store_true", help="Check for drift without writing files.")
    render.add_argument("--json", action="store_true")

    for command, help_text in (
        ("report", "Compare accepted baselines with local mirror heads."),
        ("weekly-run", "Refresh mirrors, isolate failures, and generate the weekly report."),
    ):
        report = subparsers.add_parser(command, help=help_text)
        add_common(report)
        report.add_argument("--reports-root", required=True, type=Path)
        report.add_argument("--date", required=True)
        report.add_argument("--state", type=Path)
        report.add_argument("--source-scope", choices=("public", "private"), default="public")
        report.add_argument("--json", action="store_true")

    prepare = subparsers.add_parser("prepare-review", help="Create an isolated review workspace.")
    add_common(prepare)
    prepare.add_argument("--reports-root", required=True, type=Path)
    prepare.add_argument("--date", required=True)
    prepare.add_argument("--skill", required=True)
    prepare.add_argument("--source", required=True)
    prepare.add_argument("--expected-commit", required=True)
    prepare.add_argument(
        "--additional-source",
        action="append",
        default=[],
        nargs=2,
        metavar=("SOURCE", "EXPECTED_COMMIT"),
        help="Add another source and its expected full commit to the same skill-level candidate.",
    )
    prepare.add_argument("--json", action="store_true")

    finalize = subparsers.add_parser("finalize-review", help="Validate a candidate and generate its review patch.")
    add_common(finalize)
    finalize.add_argument("--workspace", required=True, type=Path)
    finalize.add_argument("--skill", required=True)
    finalize.add_argument("--source", required=True)
    finalize.add_argument("--benefit-confirmed", action="store_true")
    finalize.add_argument("--tests-passed", action="store_true")
    finalize.add_argument("--license-ok", action="store_true")
    finalize.add_argument("--risk-reviewed", action="store_true")
    finalize.add_argument("--json", action="store_true")

    apply_review = subparsers.add_parser("apply-review", help="Apply one explicitly approved, current candidate.")
    add_common(apply_review)
    apply_review.add_argument("--workspace", required=True, type=Path)
    apply_review.add_argument("--skill", required=True)
    apply_review.add_argument("--source", required=True)
    apply_review.add_argument("--confirm-approved", action="store_true")
    apply_review.add_argument("--approval-note", required=True)
    apply_review.add_argument("--json", action="store_true")

    complete_review = subparsers.add_parser(
        "complete-review",
        help="Close an applied review after retest and advance every reviewed source baseline.",
    )
    add_common(complete_review)
    complete_review.add_argument("--workspace", required=True, type=Path)
    complete_review.add_argument("--skill", required=True)
    complete_review.add_argument("--source", required=True)
    complete_review.add_argument("--date", required=True, help="Review date in YYYY-MM-DD format.")
    complete_review.add_argument("--confirm-retest-passed", action="store_true")
    complete_review.add_argument("--json", action="store_true")

    record = subparsers.add_parser("record-review", help="Record an explicit review disposition.")
    record.add_argument("--state", required=True, type=Path)
    record.add_argument("--source", required=True)
    record.add_argument("--commit", required=True)
    record.add_argument("--accepted-baseline", required=True)
    record.add_argument("--disposition", required=True, choices=sorted(ALLOWED_DISPOSITIONS))
    record.add_argument("--confirm-reviewed", action="store_true")
    record.add_argument("--release-tag", help="Exact stable tag reviewed, when tracking stable_tags.")
    record.add_argument("--json", action="store_true")
    return parser.parse_args()


def read_toml(path: Path) -> dict[str, Any]:
    return tomllib.loads(path.read_text(encoding="utf-8"))


def load_mirror_manager() -> Any:
    module_name = "_skill_upstream_manage_repo_mirrors"
    existing = sys.modules.get(module_name)
    if existing is not None:
        return existing
    script = Path(__file__).with_name("manage_repo_mirrors.py")
    spec = importlib.util.spec_from_file_location(module_name, script)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"Cannot load mirror manager: {script}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[module_name] = module
    spec.loader.exec_module(module)
    return module


def load_sources(path: Path) -> list[SkillRecord]:
    raw = read_toml(path)
    if raw.get("schema_version") != 1:
        raise ValueError(f"{path}: schema_version must be 1")
    raw_skills = raw.get("skill", [])
    if not isinstance(raw_skills, list):
        raise ValueError(f"{path}: skill must be an array of tables")
    records: list[SkillRecord] = []
    for skill_index, item in enumerate(raw_skills):
        if not isinstance(item, dict):
            raise ValueError(f"{path}: skill[{skill_index}] must be a table")
        raw_sources = item.get("source", [])
        if not isinstance(raw_sources, list):
            raise ValueError(f"{path}: skill[{skill_index}].source must be an array of tables")
        sources_list: list[SourceRecord] = []
        for source_index, source in enumerate(raw_sources):
            if not isinstance(source, dict):
                raise ValueError(
                    f"{path}: skill[{skill_index}].source[{source_index}] must be a table"
                )
            sources_list.append(
                SourceRecord(
                id=str(source["id"]),
                mirror_id=str(source["mirror_id"]),
                repo_url=str(source["repo_url"]),
                upstream_path=str(source["upstream_path"]).strip("/"),
                skill_entry_path=str(source.get("skill_entry_path", "")).strip("/"),
                accepted_skill_entry_path=str(source.get("accepted_skill_entry_path", "")).strip("/"),
                accepted_upstream_path=str(
                    source.get("accepted_upstream_path", source["upstream_path"])
                ).strip("/"),
                path_migration_commit=str(source.get("path_migration_commit", "")).lower(),
                path_migration_evidence=tuple(
                    str(value) for value in source.get("path_migration_evidence", [])
                ),
                accepted_commit=str(source["accepted_commit"]).lower(),
                license=str(source["license"]),
                baseline_kind=str(source.get("baseline_kind", "exact")),
                update_policy=str(source.get("update_policy", "review")),
                tracked_paths=tuple(str(value).strip("/") for value in source.get("tracked_paths", [])),
                license_paths=tuple(str(value).strip("/") for value in source.get("license_paths", [])),
                evidence=tuple(str(value) for value in source.get("evidence", [])),
                evidence_files=tuple(str(value).strip("/") for value in source.get("evidence_files", [])),
                adopted=tuple(str(value) for value in source.get("adopted", [])),
                excluded=tuple(str(value) for value in source.get("excluded", [])),
                accepted_local_digest=str(source.get("accepted_local_digest", "")).lower(),
                accepted_at=str(source.get("accepted_at", "")),
            )
            )
        sources = tuple(sources_list)
        records.append(
            SkillRecord(
                name=str(item["name"]),
                status=str(item["status"]),
                last_discovery_date=str(item["last_discovery_date"]),
                last_review_date=str(item.get("last_review_date", item["last_discovery_date"])),
                notes=str(item.get("notes", "")),
                sources=sources,
            )
        )
    return records


def load_mirrors(path: Path) -> dict[str, MirrorRecord]:
    result: dict[str, MirrorRecord] = {}
    manager = load_mirror_manager()
    for item in manager.load_registry(path):
        record = MirrorRecord(
            id=item.id,
            repo_url=item.repo_url,
            branch=item.branch,
            local_path=item.local_path,
            exposure_policy=item.exposure_policy,
            git_dir_path=item.git_dir_path,
            tracking=item.tracking,
        )
        if record.id in result:
            raise ValueError(f"{path}: duplicate mirror id {record.id}")
        result[record.id] = record
    return result


def normalize_repo_url(value: str) -> str:
    return value.rstrip("/").removesuffix(".git").lower()


def canonical_path_key(path: Path) -> str:
    try:
        return path.resolve().as_posix().casefold()
    except OSError:
        return path.as_posix().casefold()


def is_safe_repo_path(value: str, allow_root: bool = False) -> bool:
    normalized = value.replace("\\", "/")
    if allow_root and normalized == ".":
        return True
    if not normalized or normalized in {".", "/"}:
        return False
    if normalized.startswith("/") or re.match(r"^[A-Za-z]:", normalized):
        return False
    return ".." not in PurePosixPath(normalized).parts


def source_repo_path(
    source: SourceRecord,
    child: str | None = None,
    *,
    accepted: bool = False,
) -> str:
    selected_path = source.accepted_upstream_path if accepted else source.upstream_path
    root = "" if selected_path == "." else selected_path.strip("/")
    if child is None:
        return root
    child = child.strip("/")
    return f"{root}/{child}" if root else child


def source_skill_entry_path(source: SourceRecord, *, accepted: bool = False) -> str:
    if accepted and source.accepted_skill_entry_path:
        return source.accepted_skill_entry_path
    if source.skill_entry_path:
        return source.skill_entry_path
    return source_repo_path(source, "SKILL.md", accepted=accepted)


def source_tracked_pathspecs(source: SourceRecord) -> list[str]:
    pathspecs: list[str] = []
    for tracked_path in source.tracked_paths:
        for accepted in (True, False):
            path = source_repo_path(source, tracked_path, accepted=accepted)
            if path not in pathspecs:
                pathspecs.append(path)
    return pathspecs


def git_object(commit: str, path: str) -> str:
    return f"{commit}:{path}" if path else f"{commit}^{{tree}}"


def parse_skill_name(path: Path) -> str:
    lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    for line in lines:
        if line.startswith("name:"):
            return line.split(":", 1)[1].strip().strip("\"'")
    return ""


def list_local_skills(root: Path, skill_name: str | None = None) -> dict[str, Path]:
    result: dict[str, Path] = {}
    if skill_name is not None:
        requested = root / skill_name
        directories = [requested] if requested.is_dir() else []
    else:
        directories = sorted(path for path in root.iterdir() if path.is_dir())
    for directory in directories:
        skill_md = directory / "SKILL.md"
        if not skill_md.is_file():
            continue
        name = parse_skill_name(skill_md)
        if not name:
            raise ValueError(f"Missing name frontmatter: {skill_md}")
        result[directory.name] = directory
    return result


def git(mirror: Path, args: list[str], timeout: int = 30) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", "-c", f"safe.directory={mirror.resolve().as_posix()}", "-C", str(mirror), *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
    )


def validate_registry(
    skills: list[SkillRecord],
    mirrors: dict[str, MirrorRecord],
    skills_root: Path,
    require_rendered: bool = False,
    skill_name: str | None = None,
) -> dict[str, Any]:
    errors: list[str] = []
    source_errors: dict[str, list[str]] = {}

    def source_error(source_id: str, message: str) -> None:
        errors.append(message)
        source_errors.setdefault(source_id, []).append(message)

    warnings: list[str] = []
    coverage_gaps: list[str] = []
    local_skills = list_local_skills(skills_root, skill_name)
    names = [record.name for record in skills]
    duplicates = sorted(name for name, count in Counter(names).items() if count > 1)
    if skill_name is None:
        if duplicates:
            errors.append(f"Duplicate skill entries: {', '.join(duplicates)}")
        missing = sorted(set(local_skills) - set(names))
        extra = sorted(set(names) - set(local_skills))
        if missing:
            coverage_gaps.append(f"Skills missing from registry: {', '.join(missing)}")
        if extra:
            errors.append(f"Registry entries without local skill: {', '.join(extra)}")
        selected_skills = skills
    else:
        matches = [record for record in skills if record.name == skill_name]
        missing = []
        if not matches:
            errors.append(f"Requested skill is not registered: {skill_name}")
        elif len(matches) > 1:
            errors.append(f"Duplicate skill entries: {skill_name}")
        if skill_name not in local_skills:
            errors.append(f"Requested local skill is missing: {skill_name}")
        selected_skills = matches[:1]

    source_ids: list[str] = []
    for skill in selected_skills:
        if skill.status not in ALLOWED_SKILL_STATUSES:
            errors.append(f"{skill.name}: unsupported status {skill.status}")
        if skill.status == "confirmed" and not skill.sources:
            errors.append(f"{skill.name}: confirmed status requires at least one source")
        if skill.status == "localized" and (skill.sources or not skill.notes.strip()):
            errors.append(f"{skill.name}: localized status requires provenance notes and separate non-Git review; Git sources are not allowed")
        if skill.status == "none" and skill.sources:
            errors.append(f"{skill.name}: none status cannot contain sources")
        if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", skill.last_review_date):
            errors.append(f"{skill.name}: last_review_date must use YYYY-MM-DD")
        if local_skills.get(skill.name):
            actual_name = parse_skill_name(local_skills[skill.name] / "SKILL.md")
            if actual_name != skill.name:
                errors.append(f"{skill.name}: directory/frontmatter mismatch ({actual_name})")
            if require_rendered and not (local_skills[skill.name] / "references" / "upstream-sources.md").is_file():
                errors.append(f"{skill.name}: rendered upstream-sources.md missing")
        for source in skill.sources:
            source_ids.append(source.id)
            mirror = mirrors.get(source.mirror_id)
            if not mirror:
                errors.append(f"{skill.name}/{source.id}: unknown mirror {source.mirror_id}")
                continue
            if normalize_repo_url(source.repo_url) != normalize_repo_url(mirror.repo_url):
                errors.append(f"{skill.name}/{source.id}: repo_url does not match mirror registry")
            if mirror.exposure_policy != "zero":
                errors.append(f"{skill.name}/{source.id}: mirror exposure_policy must be zero")
            if not SHA_PATTERN.fullmatch(source.accepted_commit):
                errors.append(f"{skill.name}/{source.id}: accepted_commit must be a full 40-character SHA")
            if source.accepted_local_digest and not SHA256_PATTERN.fullmatch(source.accepted_local_digest):
                errors.append(f"{skill.name}/{source.id}: accepted_local_digest must be a SHA-256 digest")
            if source.accepted_at and review_timestamp(source.accepted_at) is None:
                errors.append(f"{skill.name}/{source.id}: accepted_at must be an ISO timestamp with timezone")
            if not is_safe_repo_path(source.upstream_path, allow_root=True):
                errors.append(f"{skill.name}/{source.id}: upstream_path must be a safe repository-relative path")
            if not is_safe_repo_path(source.accepted_upstream_path, allow_root=True):
                errors.append(
                    f"{skill.name}/{source.id}: accepted_upstream_path must be a safe repository-relative path"
                )
            if source.skill_entry_path and not is_safe_repo_path(source.skill_entry_path):
                errors.append(
                    f"{skill.name}/{source.id}: skill_entry_path must be a safe repository-relative path"
                )
            if source.accepted_skill_entry_path and not is_safe_repo_path(source.accepted_skill_entry_path):
                errors.append(f"{skill.name}/{source.id}: accepted_skill_entry_path must be a safe repository-relative path")
            if source.update_policy not in {"review", "provenance_only"}:
                errors.append(
                    f"{skill.name}/{source.id}: unsupported update_policy {source.update_policy}"
                )
            paths_migrated = source.accepted_upstream_path != source.upstream_path
            if paths_migrated:
                if not SHA_PATTERN.fullmatch(source.path_migration_commit):
                    errors.append(
                        f"{skill.name}/{source.id}: path_migration_commit is required when upstream paths differ"
                    )
                if not source.path_migration_evidence:
                    errors.append(
                        f"{skill.name}/{source.id}: path_migration_evidence is required when upstream paths differ"
                    )
            elif source.path_migration_commit or source.path_migration_evidence:
                warnings.append(
                    f"{skill.name}/{source.id}: path migration metadata is present but upstream paths are identical"
                )
            if not source.license.strip():
                errors.append(f"{skill.name}/{source.id}: license is required")
            if not source.tracked_paths:
                errors.append(f"{skill.name}/{source.id}: tracked_paths cannot be empty")
            for tracked_path in source.tracked_paths:
                if not is_safe_repo_path(tracked_path):
                    errors.append(
                        f"{skill.name}/{source.id}: tracked path must be repository-relative: {tracked_path}"
                    )
            if not source.license_paths:
                errors.append(f"{skill.name}/{source.id}: license_paths cannot be empty")
            for license_path in source.license_paths:
                if not is_safe_repo_path(license_path):
                    errors.append(
                        f"{skill.name}/{source.id}: license path must be repository-relative: {license_path}"
                    )
            if not source.evidence:
                errors.append(f"{skill.name}/{source.id}: evidence cannot be empty")
            if not source.evidence_files:
                errors.append(f"{skill.name}/{source.id}: evidence_files cannot be empty")
            for evidence_file in source.evidence_files:
                evidence_path = skills_root / evidence_file
                try:
                    evidence_path.resolve().relative_to(skills_root.resolve().parent)
                except ValueError:
                    errors.append(f"{skill.name}/{source.id}: evidence file escapes agents root: {evidence_file}")
                    continue
                if not evidence_path.is_file():
                    source_error(source.id,f"{skill.name}/{source.id}: evidence file missing: {evidence_file}")
            try:
                if mirror.local_path.exists():
                    upstream_root = mirror.local_path if source.upstream_path == "." else mirror.local_path / source.upstream_path
                    if not upstream_root.exists():
                        if source.update_policy == "provenance_only":
                            warnings.append(
                                f"{skill.name}/{source.id}: provenance-only upstream path not present in current checkout"
                            )
                        else:
                            warnings.append(f"{skill.name}/{source.id}: upstream path not present in current checkout")
                    commit = git(mirror.local_path, ["cat-file", "-e", f"{source.accepted_commit}^{{commit}}"])
                    if commit.returncode != 0:
                        warnings.append(f"{skill.name}/{source.id}: accepted commit unavailable in local mirror")
                    else:
                        baseline_path = git(mirror.local_path, ["cat-file", "-e", git_object(
                            source.accepted_commit, source_repo_path(source, accepted=True)
                        )])
                        if baseline_path.returncode != 0:
                            source_error(source.id,f"{skill.name}/{source.id}: upstream path missing at accepted commit")
                        accepted_entry = source_skill_entry_path(source, accepted=True)
                        if git(
                            mirror.local_path,
                            ["cat-file", "-e", git_object(source.accepted_commit, accepted_entry)],
                        ).returncode != 0:
                            source_error(source.id,
                                f"{skill.name}/{source.id}: skill entry missing at accepted commit: {accepted_entry}"
                            )
                        mirror_head = current_head(mirror.local_path)
                        current_entry = source_skill_entry_path(source)
                        if mirror_head and source.update_policy != "provenance_only" and git(
                            mirror.local_path,
                            ["cat-file", "-e", git_object(mirror_head, current_entry)],
                        ).returncode != 0:
                            source_error(source.id,
                                f"{skill.name}/{source.id}: skill entry missing at current HEAD: {current_entry}"
                            )
                        for tracked_path in source.tracked_paths:
                            tracked_blob = git(
                                mirror.local_path,
                                ["cat-file", "-e", git_object(
                                    source.accepted_commit,
                                    source_repo_path(source, tracked_path, accepted=True),
                                )],
                            )
                            if tracked_blob.returncode != 0:
                                mirror_head = current_head(mirror.local_path)
                                current_tracked_blob = (
                                    git(
                                        mirror.local_path,
                                        [
                                            "cat-file",
                                            "-e",
                                            git_object(
                                                mirror_head,
                                                source_repo_path(source, tracked_path),
                                            ),
                                        ],
                                    )
                                    if mirror_head
                                    else None
                                )
                                if current_tracked_blob is None or current_tracked_blob.returncode != 0:
                                    source_error(source.id,
                                        f"{skill.name}/{source.id}: tracked path missing at accepted commit and current HEAD: {tracked_path}"
                                    )
                        for license_path in source.license_paths:
                            license_blob = git(
                                mirror.local_path,
                                ["cat-file", "-e", f"{source.accepted_commit}:{license_path}"],
                            )
                            if license_blob.returncode != 0:
                                source_error(source.id,
                                    f"{skill.name}/{source.id}: license path missing at accepted commit: {license_path}"
                                )
                            if (
                                mirror_head
                                and source.update_policy != "provenance_only"
                                and git(
                                    mirror.local_path,
                                    ["cat-file", "-e", f"{mirror_head}:{license_path}"],
                                ).returncode
                                != 0
                            ):
                                source_error(
                                    source.id,
                                    f"{skill.name}/{source.id}: license path missing at current HEAD: {license_path}",
                                )
                        if paths_migrated and SHA_PATTERN.fullmatch(source.path_migration_commit):
                            migration = source.path_migration_commit
                            migration_exists = git(
                                mirror.local_path,
                                ["cat-file", "-e", f"{migration}^{{commit}}"],
                            )
                            if migration_exists.returncode != 0:
                                source_error(source.id,
                                    f"{skill.name}/{source.id}: path migration commit unavailable"
                                )
                            else:
                                accepted_ancestor = git(
                                    mirror.local_path,
                                    ["merge-base", "--is-ancestor", source.accepted_commit, migration],
                                )
                                current_head_value = current_head(mirror.local_path)
                                migration_ancestor = (
                                    git(
                                        mirror.local_path,
                                        ["merge-base", "--is-ancestor", migration, current_head_value],
                                    )
                                    if current_head_value
                                    else None
                                )
                                if accepted_ancestor.returncode != 0:
                                    source_error(source.id,
                                        f"{skill.name}/{source.id}: migration commit does not descend from accepted_commit"
                                    )
                                if migration_ancestor is None or migration_ancestor.returncode != 0:
                                    source_error(source.id,
                                        f"{skill.name}/{source.id}: current mirror HEAD does not contain path migration commit"
                                    )
                                old_tree = git(
                                    mirror.local_path,
                                    [
                                        "rev-parse",
                                        f"{migration}^:{source_repo_path(source, accepted=True)}",
                                    ],
                                )
                                new_tree = git(
                                    mirror.local_path,
                                    ["rev-parse", f"{migration}:{source_repo_path(source)}"],
                                )
                                if (
                                    old_tree.returncode != 0
                                    or new_tree.returncode != 0
                                    or old_tree.stdout.strip() != new_tree.stdout.strip()
                                ):
                                    source_error(source.id,
                                        f"{skill.name}/{source.id}: migration commit does not preserve the upstream skill tree"
                                    )
                else:
                    warnings.append(f"{skill.name}/{source.id}: mirror is not initialized")
            except (OSError, RuntimeError, subprocess.TimeoutExpired) as exc:
                source_error(source.id, f"{skill.name}/{source.id}: source inspection failed: {type(exc).__name__}: {exc}")

    if skill_name is None:
        duplicate_sources = sorted(name for name, count in Counter(source_ids).items() if count > 1)
    else:
        all_source_counts = Counter(source.id for skill in skills for source in skill.sources)
        duplicate_sources = sorted(name for name in source_ids if all_source_counts[name] > 1)
    if duplicate_sources:
        errors.append(f"Duplicate source ids: {', '.join(duplicate_sources)}")
    return {
        "status": "invalid" if errors else ("incomplete_coverage" if coverage_gaps else "ok"),
        "skill_count": len(selected_skills),
        "registered_skill_count": len(skills),
        "local_skill_count": len(local_skills),
        "confirmed_skill_count": sum(skill.status == "confirmed" for skill in selected_skills),
        "source_count": len(source_ids),
        "requested_skill": skill_name,
        "coverage_gap_count": len(missing),
        "missing_skills": missing,
        "coverage_gaps": coverage_gaps,
        "errors": errors,
        "fatal_errors": [message for message in errors if message not in {value for values in source_errors.values() for value in values}],
        "source_errors": source_errors,
        "warnings": warnings,
    }


def render_skill_reference(skill: SkillRecord) -> str:
    lines = [
        "<!-- Generated by agent-rules/scripts/skill_upstream_maintenance.py. -->",
        "# 上游技能来源",
        "",
        f"- 状态：`{skill.status}`",
        f"- 首次统一调查：`{skill.last_discovery_date}`",
        f"- 最近来源登记审核：`{skill.last_review_date}`",
    ]
    if skill.notes:
        lines.append(f"- 说明：{skill.notes}")
    lines.extend(
        [
            "",
            "这里只记录外部上游 `skill`；论文、普通文档和模板不属于本机制。",
            "每周检查的最近观测与审核时间记录在 `reports/skill-upstream/state.json`。",
        ]
    )
    if skill.status == "localized":
        lines.extend(["", "非 Git 官方包已本地接管；官方完整包与接受快照单独比对，不由 Git 镜像扫描代替，也不自动推进接受基线。", ""])
        return "\n".join(lines).rstrip() + "\n"
    if not skill.sources:
        lines.extend(
            [
                "",
                "当前没有经用户确认的外部上游技能。以后发现候选时，先列证据并经用户逐项确认，再写入集中登记表。",
            ]
        )
        return "\n".join(lines).rstrip() + "\n"

    for source in skill.sources:
        lines.extend(
            [
                "",
                f"## {source.id}",
                "",
                f"- 仓库：{source.repo_url}",
                f"- 当前上游路径：`{source.upstream_path}`",
                f"- 接受时上游路径：`{source.accepted_upstream_path}`",
                f"- 技能入口：`{source_skill_entry_path(source)}`",
                *([f"- 接受时技能入口：`{source_skill_entry_path(source, accepted=True)}`"] if source.accepted_skill_entry_path else []),
                f"- 已接受提交：`{source.accepted_commit}`",
                *([f"- 实际接受时间：`{source.accepted_at}`"] if source.accepted_at else []),
                f"- 基线类型：`{source.baseline_kind}`",
                f"- 更新策略：`{source.update_policy}`",
                f"- 许可证：`{source.license}`",
                f"- 镜像登记：`{source.mirror_id}`",
                "",
                "### 证据",
                "",
                *[f"- {value}" for value in source.evidence],
                *[f"- 本地证据文件：`{value}`" for value in source.evidence_files],
                *(
                    [
                        "",
                        "### 路径迁移证据",
                        "",
                        f"- 迁移提交：`{source.path_migration_commit}`",
                        *[f"- {value}" for value in source.path_migration_evidence],
                    ]
                    if source.accepted_upstream_path != source.upstream_path
                    else []
                ),
                "",
                "### 已吸收",
                "",
                *([f"- {value}" for value in source.adopted] or ["- 未单独记录。"]),
                "",
                "### 明确不吸收",
                "",
                *([f"- {value}" for value in source.excluded] or ["- 未单独记录。"]),
                "",
                "### 跟踪范围",
                "",
                *[f"- `{value}`" for value in source.tracked_paths],
                "",
                "### 许可证监控",
                "",
                *[f"- `{value}`" for value in source.license_paths],
            ]
        )
    lines.extend(
        [
            "",
            "发现更新后只生成隔离候选和测试报告；用户逐项批准前，不修改本地技能源码。",
        ]
    )
    return "\n".join(lines).rstrip() + "\n"


def render_references(
    skills: list[SkillRecord],
    skills_root: Path,
    check_only: bool,
    skill_name: str | None = None,
) -> dict[str, Any]:
    selected_skills = skills
    if skill_name is not None:
        selected_skills = [skill for skill in skills if skill.name == skill_name]
        if len(selected_skills) != 1:
            raise ValueError(f"Expected exactly one registered skill named {skill_name}.")
    changed: list[str] = []
    for skill in selected_skills:
        target = skills_root / skill.name / "references" / "upstream-sources.md"
        expected = render_skill_reference(skill)
        current = target.read_text(encoding="utf-8") if target.is_file() else None
        if current == expected:
            continue
        changed.append(skill.name)
        if not check_only:
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(expected, encoding="utf-8", newline="\n")
    return {
        "status": "drift" if changed else "up_to_date",
        "changed_skills": changed,
        "check_only": check_only,
        "requested_skill": skill_name,
    }


def read_state(path: Path) -> dict[str, Any]:
    if not path.is_file():
        return {"schema_version": 1, "sources": {}, "history": []}
    data = json.loads(path.read_text(encoding="utf-8"))
    data.setdefault("schema_version", 1)
    data.setdefault("sources", {})
    data.setdefault("history", [])
    return data


def write_json(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8", newline="\n")


def current_head(mirror: Path) -> str | None:
    result = git(mirror, ["rev-parse", "HEAD"])
    return result.stdout.strip() if result.returncode == 0 else None


def git_text_at(mirror: Path, commit: str, path: str) -> str | None:
    result = git(mirror, ["show", f"{commit}:{path}"], timeout=60)
    return result.stdout if result.returncode == 0 else None


def drop_nested_key(payload: dict[str, Any], keys: tuple[str, ...]) -> None:
    current: Any = payload
    for key in keys[:-1]:
        if not isinstance(current, dict) or key not in current:
            return
        current = current[key]
    if isinstance(current, dict):
        current.pop(keys[-1], None)


def normalized_structured_version_file(name: str, text: str) -> Any:
    if name.endswith(".json"):
        payload = json.loads(text)
        if not isinstance(payload, dict):
            return payload
        normalized = copy.deepcopy(payload)
        normalized.pop("version", None)
        if name == "package-lock.json":
            packages = normalized.get("packages")
            if isinstance(packages, dict) and isinstance(packages.get(""), dict):
                packages[""].pop("version", None)
        return normalized
    payload = tomllib.loads(text)
    normalized = copy.deepcopy(payload)
    drop_nested_key(normalized, ("project", "version"))
    drop_nested_key(normalized, ("tool", "poetry", "version"))
    return normalized


def strip_skill_frontmatter_version(text: str) -> str:
    lines = text.splitlines()
    if not lines or lines[0].strip() != "---":
        return text
    end = next((index for index, line in enumerate(lines[1:], start=1) if line.strip() == "---"), None)
    if end is None:
        return text
    kept = [line for index, line in enumerate(lines) if not (index < end and re.match(r"^version\s*:", line, re.I))]
    return "\n".join(kept)


def normalize_license_declaration(value: str) -> str:
    normalized = " ".join(value.strip().split())
    if len(normalized) >= 2 and normalized[0] == normalized[-1] and normalized[0] in {"'", '"'}:
        normalized = normalized[1:-1].strip()
    return normalized.casefold()


def skill_frontmatter_license(text: str) -> str | None:
    lines = text.splitlines()
    if not lines or lines[0].strip() != "---":
        return None
    end = next((index for index, line in enumerate(lines[1:], start=1) if line.strip() == "---"), None)
    if end is None:
        return None
    for line in lines[1:end]:
        match = re.match(r"^license\s*:\s*(.+?)\s*$", line, re.I)
        if match:
            value = normalize_license_declaration(match.group(1))
            return value or None
    return None


def markdown_license_section(text: str) -> str | None:
    section_level: int | None = None
    section_lines: list[str] = []
    for raw_line in text.splitlines():
        line = re.sub(r"^\s*(?:>\s*)+", "", raw_line).strip()
        heading = re.match(r"^(#{1,6})\s+(.+?)\s*#*\s*$", line)
        if heading:
            level = len(heading.group(1))
            title = normalize_license_declaration(heading.group(2))
            if section_level is None:
                if title in {"license", "licence"}:
                    section_level = level
                continue
            if level <= section_level:
                break
        if section_level is not None and line:
            section_lines.append(" ".join(line.split()))
    if section_level is None or not section_lines:
        return None
    return normalize_license_declaration("\n".join(section_lines))


def license_declaration(path: str, text: str) -> str | None:
    name = PurePosixPath(path).name.lower()
    if name == "skill.md":
        return skill_frontmatter_license(text)
    if name.startswith("readme"):
        return markdown_license_section(text)
    return text.replace("\r\n", "\n").strip()


def changed_license_declarations(
    mirror: Path,
    source: SourceRecord,
    current: str,
    changed_paths: set[str],
) -> set[str]:
    changed: set[str] = set()
    for path in changed_paths:
        before_text = git_text_at(mirror, source.accepted_commit, path)
        current_text = git_text_at(mirror, current, path)
        if before_text is None or current_text is None:
            changed.add(path)
            continue
        before_declaration = license_declaration(path, before_text)
        current_declaration = license_declaration(path, current_text)
        if (
            before_declaration is None
            or current_declaration is None
            or before_declaration != current_declaration
        ):
            changed.add(path)
    return changed


def is_ignorable_change(
    mirror: Path,
    before: str,
    current: str,
    item: dict[str, str],
) -> bool:
    path = item["path"]
    name = Path(path).name.lower()
    if name.startswith("readme") or name in ALWAYS_IGNORED_NAMES or name in VERSION_FILE_NAMES:
        return True
    if item["change"].startswith(("A", "D")):
        return False
    old_path = item.get("old_path", path)
    before_text = git_text_at(mirror, before, old_path)
    current_text = git_text_at(mirror, current, path)
    if before_text is None or current_text is None:
        return False
    if name in STRUCTURED_VERSION_FILES:
        try:
            return normalized_structured_version_file(name, before_text) == normalized_structured_version_file(
                name, current_text
            )
        except (json.JSONDecodeError, tomllib.TOMLDecodeError, TypeError, ValueError):
            return False
    if name == "skill.md":
        return strip_skill_frontmatter_version(before_text) == strip_skill_frontmatter_version(current_text)
    return False


def source_diff(
    mirror: Path,
    source: SourceRecord,
    current: str,
    comparison_base: str | None = None,
) -> dict[str, Any]:
    baseline = git(mirror, ["cat-file", "-e", f"{source.accepted_commit}^{{commit}}"])
    if baseline.returncode != 0:
        return {
            "status": "baseline_unavailable",
            "changed": [],
            "error": f"Accepted commit unavailable: {source.accepted_commit}",
        }
    ancestor = git(mirror, ["merge-base", "--is-ancestor", source.accepted_commit, current])
    if ancestor.returncode != 0:
        return {"status": "non_fast_forward", "changed": []}
    before = comparison_base or source.accepted_commit
    comparison = git(mirror, ["merge-base", "--is-ancestor", before, current])
    if comparison.returncode != 0:
        before = source.accepted_commit

    baseline_skill_path = source_skill_entry_path(source, accepted=True)
    baseline_skill = git(
        mirror,
        ["cat-file", "-e", git_object(source.accepted_commit, baseline_skill_path)],
    )
    if baseline_skill.returncode != 0:
        return {
            "status": "baseline_unavailable",
            "changed": [],
            "error": f"Skill entry missing at accepted commit: {baseline_skill_path}",
        }
    if source.update_policy == "provenance_only":
        return {"status": "provenance_only", "changed": [], "comparison_base": before}

    current_skill_path = source_skill_entry_path(source)
    current_identity = git_object(current, current_skill_path)
    if git(mirror, ["cat-file", "-e", current_identity]).returncode != 0:
        return {
            "status": "upstream_removed_or_moved",
            "changed": [],
            "comparison_base": before,
            "error": f"Skill entry missing at current commit: {current_skill_path}",
        }

    license_diff = git(
        mirror,
        ["diff", "--name-only", source.accepted_commit, current, "--", *source.license_paths],
        timeout=60,
    )
    if license_diff.returncode != 0:
        return {"status": "diff_failed", "changed": [], "error": license_diff.stderr.strip()}
    missing_license = [
        path
        for path in source.license_paths
        if git(mirror, ["cat-file", "-e", f"{current}:{path}"]).returncode != 0
    ]
    changed_license_paths = set(license_diff.stdout.splitlines()) | set(missing_license)
    semantic_license_changes = changed_license_declarations(
        mirror,
        source,
        current,
        changed_license_paths,
    )
    if semantic_license_changes:
        changed = [
            {"change": "LICENSE", "path": path}
            for path in sorted(semantic_license_changes)
        ]
        return {"status": "license_review_required", "changed": changed, "comparison_base": before}

    pathspecs = source_tracked_pathspecs(source)
    result = git(
        mirror,
        ["diff", "--name-status", "--find-renames", before, current, "--", *pathspecs],
        timeout=60,
    )
    if result.returncode != 0:
        return {"status": "diff_failed", "changed": [], "error": result.stderr.strip()}
    changed: list[dict[str, str]] = []
    for line in result.stdout.splitlines():
        fields = line.split("\t")
        if len(fields) < 2:
            continue
        item = {"change": fields[0], "path": fields[-1]}
        if fields[0].startswith(("R", "C")) and len(fields) >= 3:
            item["old_path"] = fields[-2]
        changed.append(item)
    if not changed:
        return {"status": "no_relevant_change", "changed": [], "comparison_base": before}
    if all(is_ignorable_change(mirror, before, current, item) for item in changed):
        return {"status": "no_relevant_change", "changed": changed, "comparison_base": before}
    return {"status": "review_required", "changed": changed, "comparison_base": before}


def inspect_mirror(mirror: MirrorRecord) -> dict[str, Any]:
    base_details = {
        "local_path": str(mirror.local_path),
        "expected_git_dir_path": str(mirror.git_dir_path) if mirror.git_dir_path else None,
        "expected_branch": mirror.branch,
        "tracking": mirror.tracking,
        "expected_origin": mirror.repo_url,
    }
    if not mirror.local_path.is_dir():
        return {
            "status": "mirror_missing" if mirror.git_dir_path else "blocked_missing_git_dir",
            "head": None,
            "mirror_details": base_details,
        }
    actual_git_dir = git(mirror.local_path, ["rev-parse", "--absolute-git-dir"])
    if actual_git_dir.returncode != 0 or not actual_git_dir.stdout.strip():
        return {
            "status": "mirror_error",
            "head": None,
            "mirror_details": {
                **base_details,
                "git_dir_error": actual_git_dir.stderr.strip() or actual_git_dir.stdout.strip(),
            },
        }
    actual_git_dir_path = Path(actual_git_dir.stdout.strip())
    git_dir_matches_registry = (
        None
        if mirror.git_dir_path is None
        else canonical_path_key(actual_git_dir_path) == canonical_path_key(mirror.git_dir_path)
    )
    git_dir_details = {
        **base_details,
        "actual_git_dir_path": str(actual_git_dir_path),
        "git_dir_matches_registry": git_dir_matches_registry,
    }
    head = current_head(mirror.local_path)
    if not head:
        return {
            "status": "mirror_error",
            "head": None,
            "mirror_details": git_dir_details,
        }
    if git_dir_matches_registry is False:
        return {
            "status": "git_dir_mismatch",
            "head": head,
            "mirror_details": git_dir_details,
        }
    dirty = git(mirror.local_path, ["status", "--porcelain"])
    branch = git(mirror.local_path, ["branch", "--show-current"])
    origin = git(mirror.local_path, ["remote", "get-url", "origin"])
    if dirty.returncode != 0 or branch.returncode != 0 or origin.returncode != 0:
        return {
            "status": "mirror_error",
            "head": head,
            "mirror_details": {
                **git_dir_details,
                "status_error": dirty.stderr.strip(),
                "branch_error": branch.stderr.strip(),
                "origin_error": origin.stderr.strip(),
            },
        }
    details = {
        **git_dir_details,
        "actual_branch": branch.stdout.strip(),
        "actual_origin": origin.stdout.strip(),
        "dirty_entries": dirty.stdout.splitlines(),
    }
    if dirty.stdout.strip():
        return {"status": "dirty_mirror", "head": head, "mirror_details": details}
    release_tag = None
    if mirror.tracking == "stable_tags":
        tags = git(mirror.local_path, ["show-ref", "--tags", "--dereference"])
        manager = load_mirror_manager()
        refs = manager.stable_tag_refs(tags.stdout) if tags.returncode == 0 else {}
        release_tag = manager.latest_stable_tag({tag: sha for tag, sha in refs.items() if sha == head})
        details["release_tag"] = release_tag
        if branch.stdout.strip() or not release_tag:
            return {"status": "stable_tag_mismatch", "head": head, "mirror_details": details}
    elif branch.stdout.strip() != mirror.branch:
        return {"status": "branch_mismatch", "head": head, "mirror_details": details}
    if normalize_repo_url(origin.stdout.strip()) != normalize_repo_url(mirror.repo_url):
        return {"status": "origin_mismatch", "head": head, "mirror_details": details}
    return {"status": "healthy", "head": head, "release_tag": release_tag, "mirror_details": details}


def refresh_mirrors(mirrors_registry: Path) -> dict[str, Any]:
    manager = Path(__file__).with_name("manage_repo_mirrors.py")
    try:
        completed = subprocess.run(
            [
                sys.executable,
                "-B",
                str(manager),
                "sync",
                "--registry",
                str(mirrors_registry),
                "--json",
            ],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=600,
        )
    except subprocess.TimeoutExpired as exc:
        return {
            "status": "error",
            "error": f"Mirror manager timed out after {exc.timeout:g} seconds.",
            "exit_code": 124,
            "mirrors": [],
        }
    try:
        payload = json.loads(completed.stdout)
    except json.JSONDecodeError:
        return {
            "status": "error",
            "error": completed.stderr.strip() or "Mirror manager did not return valid JSON.",
            "exit_code": completed.returncode or 1,
            "mirrors": [],
        }
    if not isinstance(payload, dict):
        return {
            "status": "error",
            "error": "Mirror manager returned JSON with an invalid top-level type.",
            "exit_code": completed.returncode or 1,
            "mirrors": [],
        }
    payload["exit_code"] = completed.returncode
    return payload


def normalize_mirror_refresh_results(
    refresh_payload: dict[str, Any],
    mirrors: dict[str, MirrorRecord],
) -> tuple[dict[str, dict[str, Any]], str | None]:
    raw_results = refresh_payload.get("mirrors", [])
    results: dict[str, dict[str, Any]] = {}
    if isinstance(raw_results, list):
        for item in raw_results:
            if isinstance(item, dict) and isinstance(item.get("id"), str):
                results[item["id"]] = item

    manager_error = None
    if refresh_payload.get("status") == "error" or (
        refresh_payload.get("exit_code") not in {None, 0} and not results
    ):
        manager_error = compact_report_text(
            refresh_payload.get("error") or "Mirror manager failed before returning per-mirror results."
        )
        for mirror_id, mirror in mirrors.items():
            if mirror_id in results:
                continue
            health = inspect_mirror(mirror)
            details = health.get("mirror_details", {})
            results[mirror_id] = {
                "id": mirror_id,
                "status": "mirror_manager_failed",
                "local_path": str(mirror.local_path),
                "local_head": health.get("head"),
                "local_branch": details.get("actual_branch"),
                "local_dirty": bool(details.get("dirty_entries")) if details else None,
                "local_origin": details.get("actual_origin"),
                "git_dir_path": str(mirror.git_dir_path) if mirror.git_dir_path else None,
                "actual_git_dir_path": details.get("actual_git_dir_path"),
                "git_dir_matches_registry": details.get("git_dir_matches_registry"),
                "error": manager_error,
            }
    return results, manager_error


def compact_report_text(value: Any, limit: int = 1000) -> str:
    text = re.sub(r"\s+", " ", str(value or "")).strip()
    return text if len(text) <= limit else text[: limit - 3] + "..."


def mirror_result_details(result: dict[str, Any]) -> dict[str, Any]:
    keys = (
        "local_path",
        "local_head",
        "local_branch",
        "local_dirty",
        "local_origin",
        "git_dir_path",
        "actual_git_dir_path",
        "git_dir_matches_registry",
        "local_error",
        "failed_command",
        "failed_exit_code",
        "timed_out",
        "remote_head",
        "remote_reachable",
        "remote_error",
        "timeout_seconds",
    )
    return {key: result[key] for key in keys if key in result}


def source_identity_payload(source: SourceRecord) -> dict[str, Any]:
    return {
        "id": source.id,
        **({"accepted_skill_entry_path": source.accepted_skill_entry_path} if source.accepted_skill_entry_path else {}),
        "mirror_id": source.mirror_id,
        "repo_url": source.repo_url,
        "upstream_path": source.upstream_path,
        "skill_entry_path": source.skill_entry_path,
        "accepted_upstream_path": source.accepted_upstream_path,
        "path_migration_commit": source.path_migration_commit,
        "path_migration_evidence": list(source.path_migration_evidence),
        "accepted_commit": source.accepted_commit,
        "license": source.license,
        "baseline_kind": source.baseline_kind,
        "update_policy": source.update_policy,
        "tracked_paths": list(source.tracked_paths),
        "license_paths": list(source.license_paths),
        "evidence": list(source.evidence),
        "evidence_files": list(source.evidence_files),
        "adopted": list(source.adopted),
        "excluded": list(source.excluded),
    }


def review_source_contexts(context: dict[str, Any]) -> list[dict[str, Any]]:
    primary = {
        key: context[key]
        for key in (
            "source",
            "accepted_commit",
            "accepted_upstream_path",
            "upstream_path",
            "path_migration_commit",
            "current_upstream_commit",
            "tracking",
            "current_release_tag",
            "source_identity",
        )
        if key in context
    }
    entries = [primary]
    additional = context.get("additional_sources", [])
    if not isinstance(additional, list):
        raise ValueError("Review context additional_sources must be a list.")
    entries.extend(additional)

    normalized: list[dict[str, Any]] = []
    seen: set[str] = set()
    for entry in entries:
        if not isinstance(entry, dict):
            raise ValueError("Each review source context must be an object.")
        source_id = str(entry.get("source", ""))
        if not source_id:
            raise ValueError("Each review source context must name a source.")
        if source_id in seen:
            raise ValueError(f"Duplicate review source context: {source_id}")
        seen.add(source_id)
        normalized.append(dict(entry))
    return normalized


def review_scope_payload(context: dict[str, Any]) -> dict[str, Any]:
    additional_evidence = context.get("additional_review_evidence", [])
    if not isinstance(additional_evidence, list):
        raise ValueError("Review context additional_review_evidence must be a list.")
    return {
        "skill": str(context.get("skill", "")),
        "source_contexts": review_source_contexts(context),
        "local_tree_hash": str(context.get("local_tree_hash", "")).lower(),
        "additional_review_evidence": [str(value) for value in additional_evidence],
    }


def review_scope_hash(context: dict[str, Any]) -> str:
    canonical = json.dumps(
        review_scope_payload(context),
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def validate_finalized_review_integrity(context: dict[str, Any], workspace: Path) -> None:
    evidence_hashes = context.get("review_evidence_sha256")
    if not isinstance(evidence_hashes, dict):
        raise ValueError("Finalized review evidence hashes are missing.")
    missing = REQUIRED_REVIEW_EVIDENCE - {str(name) for name in evidence_hashes}
    if missing:
        raise ValueError(f"Required review evidence hashes are missing: {sorted(missing)}")
    for name, expected_hash in evidence_hashes.items():
        name = str(name)
        expected_hash = str(expected_hash).lower()
        if not is_safe_repo_path(name) or not SHA256_PATTERN.fullmatch(expected_hash):
            raise ValueError(f"Invalid review evidence hash: {name}")
        evidence_path = workspace / name
        if not evidence_path.is_file() or file_hash(evidence_path) != expected_hash:
            raise ValueError(f"Review evidence changed after finalization: {name}")

    stored_scope_hash = str(context.get("review_scope_sha256", "")).lower()
    if not SHA256_PATTERN.fullmatch(stored_scope_hash) or review_scope_hash(context) != stored_scope_hash:
        raise ValueError("Review source scope changed after finalization.")

    candidate_hash = str(context.get("candidate_tree_hash", "")).lower()
    old_hash = str(context.get("old_skill_tree_hash", "")).lower()
    patch_hash = str(context.get("candidate_patch_sha256", "")).lower()
    if (
        not SHA256_PATTERN.fullmatch(candidate_hash)
        or tree_hash(workspace / "candidate_skill") != candidate_hash
        or not SHA256_PATTERN.fullmatch(old_hash)
        or tree_hash(workspace / "old_skill") != old_hash
        or not SHA256_PATTERN.fullmatch(patch_hash)
        or file_hash(workspace / "candidate.patch") != patch_hash
    ):
        raise ValueError("Finalized candidate evidence changed after finalization.")


def validate_review_source_contexts_current(
    skill: SkillRecord,
    mirrors: dict[str, MirrorRecord],
    context: dict[str, Any],
) -> list[dict[str, Any]]:
    sources_by_id = {record.id: record for record in skill.sources}
    source_contexts = review_source_contexts(context)
    for source_context in source_contexts:
        current_source_id = str(source_context["source"])
        current_source = sources_by_id.get(current_source_id)
        if not current_source:
            raise ValueError(f"Unknown source for {skill.name}: {current_source_id}")
        if str(source_context.get("accepted_commit", "")).lower() != current_source.accepted_commit:
            raise ValueError(f"Accepted baseline changed for {current_source_id}.")
        if (
            source_context.get("accepted_upstream_path", current_source.accepted_upstream_path)
            != current_source.accepted_upstream_path
        ):
            raise ValueError(f"Accepted upstream path changed for {current_source_id}.")
        if source_context.get("upstream_path", current_source.upstream_path) != current_source.upstream_path:
            raise ValueError(f"Current upstream path changed for {current_source_id}.")
        if (
            str(source_context.get("path_migration_commit", current_source.path_migration_commit)).lower()
            != current_source.path_migration_commit
        ):
            raise ValueError(f"Path migration identity changed for {current_source_id}.")
        expected_identity = source_context.get("source_identity")
        if not isinstance(expected_identity, dict):
            raise ValueError(f"Finalized source identity is missing for {current_source_id}.")
        if expected_identity != source_identity_payload(current_source):
            raise ValueError(f"Source identity changed for {current_source_id}.")
        mirror = mirrors.get(current_source.mirror_id)
        if mirror is None:
            raise ValueError(f"Unknown mirror for {current_source_id}: {current_source.mirror_id}")
        health = inspect_mirror(mirror)
        if health["status"] != "healthy":
            raise ValueError(f"Mirror for {current_source_id} is not healthy: {health['status']}")
        if health["head"] != str(source_context.get("current_upstream_commit", "")).lower():
            raise ValueError(f"Upstream HEAD changed for {current_source_id}.")
        if (
            source_context.get("tracking", "branch") != mirror.tracking
            or source_context.get("current_release_tag") != health.get("release_tag")
        ):
            raise ValueError(f"Upstream release identity changed for {current_source_id}.")
        diff_status = source_diff(mirror.local_path, current_source, health["head"])
        if diff_status["status"] != "review_required":
            raise ValueError(
                f"Source {current_source_id} is no longer eligible for candidate review: "
                f"{diff_status['status']}"
            )
    return source_contexts


def finalized_candidate_index(
    reports_root: Path,
    skills: list[SkillRecord],
    mirrors: dict[str, MirrorRecord],
) -> tuple[dict[tuple[str, str, str, str], dict[str, Any]], list[dict[str, Any]]]:
    index: dict[tuple[str, str, str, str], dict[str, Any]] = {}
    valid_by_skill: dict[str, list[tuple[dict[str, Any], list[tuple[str, str, str, str]]]]] = {}
    conflicts: list[dict[str, Any]] = []
    skills_by_name = {skill.name: skill for skill in skills}
    if not reports_root.is_dir():
        return index, conflicts
    for context_path in reports_root.glob("*/*/*/review-context.json"):
        try:
            context = json.loads(context_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        if context.get("candidate_status") != "awaiting_approval":
            continue
        workspace = context_path.parent
        if not (workspace / "old_skill").is_dir() or not (workspace / "candidate_skill").is_dir():
            continue
        if any(not (workspace / name).is_file() for name in FINALIZED_CANDIDATE_FILES):
            continue
        skill_name = str(context.get("skill", ""))
        skill = skills_by_name.get(skill_name)
        if skill is None:
            continue
        try:
            validate_finalized_review_integrity(context, workspace)
            source_contexts = validate_review_source_contexts_current(skill, mirrors, context)
        except ValueError:
            continue
        candidate = {
            "workspace": str(workspace.resolve()),
            "finalized_at": str(context.get("finalized_at", "")),
            "source_count": len(source_contexts),
        }
        candidate_keys = [
            (
                skill_name,
                str(source_context["source"]),
                str(source_context["accepted_commit"]).lower(),
                str(source_context["current_upstream_commit"]).lower(),
            )
            for source_context in source_contexts
        ]
        if all(SHA_PATTERN.fullmatch(key[2]) and SHA_PATTERN.fullmatch(key[3]) for key in candidate_keys):
            valid_by_skill.setdefault(skill_name, []).append((candidate, candidate_keys))

    for skill_name, entries in valid_by_skill.items():
        workspaces = sorted({candidate["workspace"] for candidate, _ in entries})
        if len(workspaces) > 1:
            conflicts.append(
                {
                    "skill": skill_name,
                    "workspaces": workspaces,
                    "problem": "同一技能存在多个独立的待批准候选，无法安全地只批准一次。",
                    "impact": "所有候选暂不恢复为 awaiting_approval；相关来源重新进入差异评估，避免重复批准或漏审来源。",
                    "automatic_action": "保留各隔离候选及证据，未修改技能源码、accepted_commit 或 last_reviewed_commit。",
                    "repair_plan": [
                        "比较各候选的上游差异和本地候选改动，确认合并范围。",
                        "从同一正式技能快照创建一个组合候选，并用 --additional-source 纳入其余来源。",
                        "运行组合评测、回归测试和许可证复核后，只定稿一个技能级候选。",
                    ],
                    "approval_required": False,
                    "approval_reason": "合并候选和重新测试是安全的隔离操作；应用仍需用户逐技能批准。",
                }
            )
            continue
        for candidate, candidate_keys in entries:
            for key in candidate_keys:
                previous = index.get(key)
                if previous is None or (candidate["finalized_at"], candidate["workspace"]) > (
                    previous["finalized_at"],
                    previous["workspace"],
                ):
                    index[key] = candidate
    return index, conflicts


def diagnose_report_row(
    row: dict[str, Any],
    source: SourceRecord | None,
    mirror: MirrorRecord,
) -> dict[str, Any]:
    status = str(row["status"])
    if status not in DIAGNOSTIC_STATUSES:
        return {}

    mirror_path = str(mirror.local_path)
    network_target = mirror.repo_url
    details = row.get("mirror_details") if isinstance(row.get("mirror_details"), dict) else {}
    detail_errors = " | ".join(
        compact_report_text(details.get(key))
        for key in (
            "local_error",
            "git_dir_error",
            "status_error",
            "branch_error",
            "origin_error",
        )
        if compact_report_text(details.get(key))
    )
    error = compact_report_text(row.get("error") or detail_errors)
    effective_status = status
    if status == "mirror_blocked":
        lowered = error.lower()
        mirror_status = str(row.get("mirror_status", ""))
        if mirror_status in {
            "blocked_missing_git_dir",
            "git_dir_mismatch",
            "tracked_diff_failed",
            "stable_tag_mismatch",
        }:
            effective_status = mirror_status
        elif details.get("git_dir_matches_registry") is False:
            effective_status = "git_dir_mismatch"
        elif details.get("local_dirty") or "uncommitted changes" in lowered:
            effective_status = "dirty_mirror"
        elif "origin" in lowered and ("mismatch" in lowered or "does not match" in lowered):
            effective_status = "origin_mismatch"
        elif "branch" in lowered and ("mismatch" in lowered or "does not match" in lowered):
            effective_status = "branch_mismatch"
        elif "permission denied" in lowered or "access is denied" in lowered:
            effective_status = "permission_denied"
        elif any(
            marker in lowered
            for marker in (
                "non-fast-forward",
                "not a fast-forward",
                "not possible to fast-forward",
            )
        ):
            effective_status = "mirror_non_fast_forward"
        elif "timed out" in lowered or "timeout" in lowered:
            effective_status = "remote_timeout"
        else:
            effective_status = "mirror_refresh_failed"

    if source is None:
        automatic_action = (
            "已隔离该镜像刷新失败并保留现有镜像与状态证据；未修改技能源码、来源登记、"
            "accepted_commit 或 last_reviewed_commit。其他镜像和正式来源继续检查。"
        )
    else:
        automatic_action = (
            "已隔离该来源并保留现有镜像与状态证据；未生成或应用候选，未修改本地技能、"
            "accepted_commit 或 last_reviewed_commit。其他健康来源继续检查。"
        )
    actual_branch = compact_report_text(details.get("actual_branch") or details.get("local_branch")) or "未知"
    actual_origin = compact_report_text(details.get("actual_origin") or details.get("local_origin")) or "未知"

    if effective_status in {"source_validation_failed", "source_check_failed"}:
        problem = f"来源 `{source.id if source else mirror.id}` 的证据或检查不可用：{error}"
        impact = "本来源本轮检查不完整；保留最近成功时间、审核结论和接受基线，其他健康来源继续汇总。"
        repair_plan = ["按本项原始错误核对准确提交、入口和证据文件；不把入口迁移当作接受正文变化。",
                       "补齐证据或修复已授权的问题后重新检查该来源并刷新摘要；不从旧摘要推断本轮成功。"]
        approval_required = False
        approval_reason = "只读诊断及已有准确授权范围内的修复继续执行；来源身份或接受范围改变另行批准。"
    elif effective_status == "blocked_missing_git_dir":
        problem = (
            f"镜像工作树 `{mirror_path}` 不存在，登记表也未配置外置 `git_dir_path`；"
            "为避免在同步盘内重新创建 `.git`，检查和同步均已停止。"
        )
        impact = "没有可验证的本地镜像，无法刷新上游、比较接受基线或生成候选。"
        repair_plan = [
            "为该镜像选择唯一的绝对 `git_dir_path`，路径必须位于同步盘、技能源码目录和各运行时技能目录之外。",
            "把该路径写入 repo-mirrors.toml；核对仓库 URL、分支和 zero-exposure 工作树路径。",
            "重跑镜像 check，确认状态变为 needs_init；再运行 sync，用 `--separate-git-dir` 创建干净镜像。",
            "验证实际 Git 目录、origin、branch、HEAD 和干净工作树后重跑 weekly-run。",
        ]
        approval_required = True
        approval_reason = "新增正式镜像路径配置会改变维护登记，需要用户批准；只读核对不需要批准。"
    elif effective_status == "git_dir_mismatch":
        expected_git_dir = compact_report_text(
            details.get("git_dir_path") or details.get("expected_git_dir_path")
        ) or "未记录"
        actual_git_dir = compact_report_text(details.get("actual_git_dir_path")) or "未知"
        problem = (
            f"镜像声明的 Git 元数据目录 `{expected_git_dir}` 与 Git 实际使用目录 "
            f"`{actual_git_dir}` 不一致。"
        )
        impact = "zero-exposure 边界无法证明，继续刷新可能把 `.git` 留在同步盘或操作错误的对象数据库。"
        repair_plan = [
            f"只读运行 `git -C \"{mirror_path}\" rev-parse --absolute-git-dir`，并核对登记值和实际目录。",
            "保留现有工作树和 Git 元数据；检查 `.git` 文件或目录、对象库完整性、origin、branch 和 HEAD。",
            "优先在新 zero-exposure 工作树按登记的外置 Git 目录重新克隆并验证，不自动移动或删除旧 Git 元数据。",
            "若登记值本身错误，保存来源身份和路径证据，经用户批准后修正 repo-mirrors.toml，再重跑 weekly-run。",
        ]
        approval_required = True
        approval_reason = "迁移 Git 元数据或修改正式登记路径可能影响仓库历史与同步边界，需要用户批准。"
    elif effective_status == "tracked_diff_failed":
        problem = "镜像已刷新，但 Git 未能完整提取更新前后跟踪路径的文件差异。"
        impact = "自动化不能证明哪些已登记上游技能发生变化，因此不会把本次结果当作无变化，也不会生成候选。"
        repair_plan = [
            "保留 before_head、after_head 和原始 Git 错误，确认失败是超时、对象缺失、路径问题还是仓库损坏。",
            "用报告中的两个提交和相同 tracked path 只读重跑 `git diff --name-only`。",
            "若对象缺失或镜像损坏，在新 zero-exposure 目录建立干净镜像并复核两个提交。",
            "差异提取成功后重跑 weekly-run；不得把失败结果记录为 no-impact。",
        ]
        approval_required = False
        approval_reason = "只读重试和新建隔离镜像不需要批准；清理旧镜像或改登记仍需另行批准。"
    elif effective_status == "dirty_mirror":
        problem = f"上游镜像 `{mirror_path}` 含未提交修改，自动刷新为避免覆盖本地内容而停止。"
        impact = "该来源无法确认最新提交，也不能生成可信候选；同一技能的其他健康来源不受影响。"
        repair_plan = [
            f"只读运行 `git -C \"{mirror_path}\" status --short` 和 `git -C \"{mirror_path}\" diff`，保存并判断修改归属。",
            "默认保留原镜像；在新的 zero-exposure 目录建立干净镜像，不清理、不 reset 原目录。",
            "验证新镜像的 origin、branch、HEAD、工作树和许可证后，更新镜像登记并重跑 weekly-run。",
            "只有确认旧修改无需保留时，才在用户逐项批准后清理旧镜像。",
        ]
        approval_required = True
        approval_reason = "读取和新建隔离镜像不需批准；清理现有修改或切换登记路径前需要用户批准。"
    elif effective_status == "stable_tag_mismatch":
        problem = "稳定版镜像没有停在来源仓库可验证的正式语义版本标签上。"
        impact = "本轮不能确认正式发行身份，不能据此推进接受基线或形成升级结论。"
        repair_plan = [
            "只读核对 origin、工作树、官方稳定标签及其 peeled commit。",
            "保留现场，在隔离目录确认稳定版本和历史连续性，不用开发分支替代正式版。",
            "取得准确授权后修复镜像；不强制移动标签、不丢弃本地修改。",
        ]
        approval_required = True
        approval_reason = "改变不明镜像或来源身份需要准确授权。"
    elif effective_status == "branch_mismatch":
        problem = f"镜像当前分支 `{actual_branch}` 与登记分支 `{mirror.branch}` 不一致。"
        impact = "当前 HEAD 可能不是登记来源的预期历史，继续比较会把错误分支变化当成上游更新。"
        source_identity_step = (
            f"确认上游路径 `{source.upstream_path}` 在哪条分支持续维护，并核对接受提交 "
            f"`{source.accepted_commit}` 的归属。"
            if source is not None
            else "核对该镜像登记分支与当前跟踪用途，确认是否仍需保留这条镜像登记。"
        )
        repair_plan = [
            f"只读核对 `{mirror_path}` 的当前分支、远端分支和登记分支 `{mirror.branch}`。",
            source_identity_step,
            "若登记正确，在新 zero-exposure 目录克隆正确分支；若登记错误，保留证据并经用户确认后修改登记表。",
            "验证干净工作树和提交连续性后重跑 weekly-run。",
        ]
        approval_required = True
        approval_reason = "切换现有镜像分支或修改登记分支会改变跟踪对象，需要用户批准。"
    elif effective_status == "origin_mismatch":
        problem = f"镜像 origin `{actual_origin}` 与登记仓库 `{mirror.repo_url}` 不一致。"
        impact = "来源身份无法确认，自动刷新可能从错误仓库取回内容，因此该来源被阻止。"
        repair_plan = [
            f"只读核对 `{mirror_path}` 的 `remote -v`、登记 URL 和接受提交来源。",
            "确认正确仓库及其许可证、默认分支和上游技能路径。",
            "默认保留原镜像并从登记 URL 新建 zero-exposure 镜像；若登记 URL 错误，经用户确认后修正登记表。",
            "验证来源身份和提交历史后重跑 weekly-run。",
        ]
        approval_required = True
        approval_reason = "修改 origin 或来源登记会改变上游身份，需要用户批准。"
    elif effective_status == "permission_denied":
        problem = f"镜像 `{mirror_path}` 的工作树或 Git 元数据拒绝写入，刷新失败。"
        impact = "本地镜像停留在旧提交，无法判断当前上游变化，现有候选也必须先检查是否过期。"
        repair_plan = [
            "保留当前镜像作为证据，检查报错文件的 Windows ACL、只读属性、锁文件和占用进程。",
            "优先在新的 zero-exposure 目录建立干净镜像，验证 URL、分支、HEAD、工作树和许可证。",
            "干净镜像可用后更新镜像登记并重跑 weekly-run，再检查候选提交是否仍是当前 HEAD。",
            "只有新镜像方案不可用时，才在用户批准后最小范围修复报错文件的 ACL；不递归放宽整个目录权限。",
        ]
        approval_required = True
        approval_reason = "新建隔离镜像不需批准；修改 Windows ACL 或替换 Git 元数据前需要用户批准。"
    elif effective_status == "mirror_non_fast_forward":
        problem = "镜像本地分支与 fetch 后的远端跟踪分支发生非快进分叉，本地快进安全检查拒绝合并。"
        impact = "自动化无法确定应保留哪段历史，强制 reset 可能丢失本地证据。"
        repair_plan = [
            f"只读检查 `{mirror_path}` 的 merge-base、reflog 和本地/远端提交图。",
            "保留现有镜像，在新 zero-exposure 目录克隆远端当前分支并核对来源路径与许可证。",
            "比较旧镜像独有提交，确认是否需要保存为补丁或独立分支。",
            "经用户确认历史处理方式后更新镜像登记并重跑 weekly-run；不对旧镜像执行强制 reset。",
        ]
        approval_required = True
        approval_reason = "选择丢弃、保留或迁移分叉提交属于历史处理决策，需要用户批准。"
    elif effective_status == "remote_timeout":
        problem = f"镜像刷新或远端查询 `{network_target}` 超过单仓库超时预算。"
        impact = "本次无法确认远端 HEAD；报告保留本地提交，但不会据此生成候选。"
        repair_plan = [
            f"保留本次错误并记录准确访问目标 `{network_target}`，区分 DNS、TCP、TLS 和 HTTP/Git 响应阶段。",
            "在不修改镜像的前提下，对同一目标执行有次数上限的 `curl.exe -I` 或 `git ls-remote` 复测，确认是瞬时故障还是持续不可达。",
            "单次 TLS 握手超时只说明该次连接没有按时完成，不能据此判断 VPN 不可用；代理、DNS、远端服务或本机 TLS 配置必须由复测证据区分。",
            "网络恢复后重跑 weekly-run；若反复超时，再评估是否需要调整单仓库超时。",
        ]
        approval_required = False
        approval_reason = "只读网络诊断和按现有配置重试不需要用户批准。"
    elif effective_status == "mirror_refresh_failed":
        problem = f"镜像管理器未能完成对 `{network_target}` 的刷新，当前错误尚不能安全归类为权限、工作树、分支或远端身份问题。"
        impact = "该来源停留在已知本地提交，不能生成新的候选。"
        repair_plan = [
            "按原始错误定位失败阶段：clone、fetch、本地 `merge --ff-only`、网络或本地 Git 仓库检查。",
            f"只读核对镜像状态、origin、branch、HEAD 和准确目标 `{network_target}` 的远端可达性。",
            "优先保留原镜像并在新 zero-exposure 目录复现；修复后重跑 weekly-run。",
            "若修复需要清理、重置、改权限或改登记表，先取得用户批准。",
        ]
        approval_required = False
        approval_reason = "只读诊断和新建隔离镜像不需批准；任何破坏性修复仍需另行批准。"
    elif status == "mirror_missing":
        problem = f"登记的镜像目录 `{mirror_path}` 不存在。"
        impact = "没有本地比较副本，无法验证接受基线或检查上游更新。"
        repair_plan = [
            "核对镜像登记路径、仓库 URL、分支和 zero-exposure 位置。",
            f"从 `{mirror.repo_url}` 的 `{mirror.branch}` 分支新建干净镜像，不写入任何技能加载目录。",
            "验证工作树、HEAD、接受提交和许可证后重跑 weekly-run。",
        ]
        approval_required = False
        approval_reason = "按现有登记新建 zero-exposure 镜像不改变技能源码或接受基线。"
    elif status == "mirror_error":
        problem = f"镜像 `{mirror_path}` 无法被 Git 正常读取，或状态、分支、origin 检查失败。"
        impact = "镜像完整性无法确认，不能用它生成上游差异或候选。"
        repair_plan = [
            "保留原目录，记录失败的 Git 子命令和错误。",
            "检查仓库结构、Git 元数据、锁文件、ACL 和磁盘状态。",
            "优先新建干净 zero-exposure 镜像并验证；不要自动删除或 reset 原目录。",
            "新镜像验证通过后更新登记并重跑 weekly-run。",
        ]
        approval_required = False
        approval_reason = "只读检查和新建隔离镜像不需批准；清理旧目录或改权限需另行批准。"
    elif status == "baseline_unavailable":
        problem = f"镜像中找不到已接受提交 `{source.accepted_commit}`。"
        impact = "无法证明当前上游相对本地已吸收基线的变化，候选生成被阻止。"
        repair_plan = [
            "检查镜像是否为浅克隆，并获取完整分支、tag 和必要历史后再次验证该提交。",
            "从远端、旧镜像或归档证据定位原接受提交，核对仓库身份。",
            "若上游重写历史，只在找到 tracked paths 与许可证完全等价的提交后提出基线身份迁移。",
            "没有等价证据时保留原 accepted_commit，改用人工两树比较，不把当前 HEAD 直接设为已接受基线。",
        ]
        approval_required = True
        approval_reason = "任何 accepted_commit 身份迁移都需要用户批准和等价证据。"
    elif status == "non_fast_forward":
        current = compact_report_text(row.get("current_commit")) or "未知"
        problem = f"已接受提交 `{source.accepted_commit}` 不是当前上游 `{current}` 的祖先，历史可能被强制推送或发生分叉。"
        impact = "线性差异不可信，自动化不能判断哪些变化属于正常更新。"
        repair_plan = [
            "只读检查 merge-base、提交图、远端 reflog 或发布 tag，确认历史重写范围。",
            "比较接受提交与新历史中候选等价提交的 tracked paths、tree hash 和许可证。",
            "若找到内容等价提交，经用户批准后只迁移基线身份；若找不到，保留旧镜像并做人工两树比较。",
            "完成历史连续性审查后重跑 weekly-run，不执行强制 reset。",
        ]
        approval_required = True
        approval_reason = "历史身份迁移或分叉处理会改变信任基线，需要用户批准。"
    elif status == "diff_failed":
        problem = "Git 无法完成接受基线与当前提交之间的许可证或跟踪路径差异提取。"
        impact = "变更文件清单不完整，无法开展收益评估或生成候选。"
        repair_plan = [
            "查看原始 Git 错误，分别验证两个提交对象、许可证路径和 tracked paths 是否存在。",
            "用相同参数只读重试 diff，确认是否为瞬时锁、路径或对象数据库问题。",
            "若镜像损坏，保留原目录并新建干净 zero-exposure 镜像后重跑 weekly-run。",
        ]
        approval_required = False
        approval_reason = "只读验证、重试和新建隔离镜像不需要用户批准。"
    elif status == "upstream_removed_or_moved":
        problem = f"当前上游提交中找不到登记路径 `{source.upstream_path}` 下的技能入口，技能可能被删除或移动。"
        impact = "不能仅凭相似名称继续跟踪；自动改路径可能把另一个技能误认为原来源。"
        repair_plan = [
            "用 Git rename 历史、文件清单、blob/tree hash 和提交说明查找旧路径去向。",
            "比较候选新路径的 SKILL.md、脚本、参考文件和许可证，确认是否为同一技能的连续迁移。",
            "确认后保留 accepted_commit，并在登记表记录旧路径、新路径和迁移证据，再重新生成来源页。",
            "运行 validate、render 和相关测试；元数据修正单独提交，不把当前 HEAD 自动当作已吸收基线。",
        ]
        approval_required = True
        approval_reason = "确认新路径属于同一来源并修改正式登记，需要用户逐来源批准。"
    else:
        changed_paths = ", ".join(item.get("path", "") for item in row.get("changed", [])) or "登记的许可证路径"
        problem = f"许可证文件发生变化、缺失或被替换：{changed_paths}。"
        impact = "继续吸收上游内容可能改变复制、修改、再分发或署名义务，因此候选生成被阻止。"
        repair_plan = [
            "对比 accepted_commit 与当前提交的许可证全文、文件路径和 SPDX 标识。",
            "确认变化影响的上游技能文件、第三方依赖及本地已吸收内容。",
            "记录兼容性结论和必须履行的署名、NOTICE 或分发义务；不确定时保持阻止状态。",
            "只有许可证允许且用户明确批准后，才恢复收益评估；不自动更新 accepted_commit。",
        ]
        approval_required = True
        approval_reason = "许可证兼容性和新增义务需要人工复核与用户批准。"

    if status == "mirror_blocked":
        mirror_status = compact_report_text(row.get("mirror_status")) or "unknown"
        problem = f"镜像刷新被阻止（镜像管理器状态：`{mirror_status}`）。{problem}"
    if source is None:
        impact = (
            "该镜像未被正式 skill source 引用，因此本次正式来源和待批准候选不受影响；"
            "但整批镜像刷新不完整，weekly-run 必须返回非零并在摘要中保留异常。"
        )
    if error:
        problem += f" 原始错误：{error}"
    return {
        "problem": problem,
        "impact": impact,
        "repair_plan": repair_plan,
        "automatic_action": automatic_action,
        "approval_required": approval_required,
        "approval_reason": approval_reason,
    }


def markdown_report_text(value: Any) -> str:
    return compact_report_text(value).replace("`", "'") or "-"


def review_timestamp(value: Any) -> datetime | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    return parsed.astimezone(timezone.utc) if parsed.tzinfo is not None else None


def latest_review_metadata(source: SourceRecord, source_state: dict[str, Any]) -> dict[str, Any]:
    metadata = {key: source_state.get(key) for key in (
        "last_reviewed_commit", "last_reviewed_at", "last_disposition",
        "reviewed_against_accepted_commit",
    )}
    accepted_time = review_timestamp(source.accepted_at)
    reviewed_time = review_timestamp(metadata["last_reviewed_at"])
    # Preserve an undated historical decision instead of guessing its order.
    uncertain = bool(accepted_time and metadata["last_reviewed_commit"] and reviewed_time is None)
    metadata["review_order_uncertain"] = uncertain
    if accepted_time and not uncertain and (reviewed_time is None or accepted_time >= reviewed_time):
        metadata.update({
            "last_reviewed_commit": source.accepted_commit,
            "last_reviewed_at": source.accepted_at,
            "last_disposition": "accepted",
            "reviewed_against_accepted_commit": source.accepted_commit,
        })
    return metadata


def build_report(
    skills: list[SkillRecord],
    mirrors: dict[str, MirrorRecord],
    reports_root: Path,
    date: str,
    state_path: Path,
    mirror_results: dict[str, dict[str, Any]] | None = None,
    mirror_refresh_exit_code: int | None = None,
    mirror_manager_error: str | None = None,
    preflight_validation: dict[str, Any] | None = None,
    skills_root: Path | None = None,
    source_scope: str = "public",
) -> dict[str, Any]:
    if source_scope not in {"public", "private"}:
        raise ValueError("source_scope must be public or private")
    if mirror_manager_error:
        mirror_results, _ = normalize_mirror_refresh_results(
            {
                "status": "error",
                "error": mirror_manager_error,
                "exit_code": mirror_refresh_exit_code or 1,
                "mirrors": list((mirror_results or {}).values()),
            },
            mirrors,
        )
    state = read_state(state_path)
    candidates, candidate_conflicts = finalized_candidate_index(reports_root, skills, mirrors)
    rows: list[dict[str, Any]] = []
    local_skills: list[dict[str, Any]] = []
    now = datetime.now(timezone.utc).isoformat()
    for skill in skills:
        local_digest = (
            local_skill_digest(skills_root / skill.name)
            if skills_root is not None and (skills_root / skill.name / "SKILL.md").is_file()
            else None
        )
        local_skills.append({
            "name": skill.name,
            "skill": skill.name,
            "skill_key": f"{source_scope}:{skill.name}",
            "source_scope": source_scope,
            "status": skill.status,
            "local_digest": local_digest,
            "adopted": [{
                "source": source.id,
                "adopted": list(source.adopted),
                "excluded": list(source.excluded),
                "accepted_commit": source.accepted_commit,
                "accepted_local_digest": source.accepted_local_digest or None,
            } for source in skill.sources],
        })
        for source in skill.sources:
            mirror = mirrors[source.mirror_id]
            source_state = state["sources"].setdefault(source.id, {})
            refresh_result = mirror_results.get(source.mirror_id) if mirror_results else None
            release_tag = None
            try:
                validation_errors = (preflight_validation or {}).get("source_errors", {}).get(source.id, [])
                if validation_errors:
                    row = {
                        "skill": skill.name, "source": source.id,
                        "status": "source_validation_failed", "current_commit": None,
                        "changed": [], "error": "; ".join(validation_errors),
                        "validation_errors": validation_errors,
                    }
                elif refresh_result and refresh_result.get("status") not in SUCCESSFUL_MIRROR_REFRESH_STATUSES:
                    row = {
                        "skill": skill.name,
                        "source": source.id,
                        "status": "mirror_blocked",
                        "current_commit": refresh_result.get("local_head") or refresh_result.get("after_head"),
                        "changed": [],
                        "mirror_status": refresh_result.get("status"),
                        "error": refresh_result.get("error") or refresh_result.get("remote_error"),
                        "mirror_details": mirror_result_details(refresh_result),
                    }
                else:
                    health = inspect_mirror(mirror)
                    head = health["head"]
                    release_tag = health.get("release_tag")
                    if health["status"] != "healthy":
                        row = {
                            "skill": skill.name,
                            "source": source.id,
                            "status": health["status"],
                            "current_commit": head,
                            "changed": [],
                            "mirror_details": health.get("mirror_details", {}),
                        }
                    elif source.update_policy == "provenance_only":
                        row = {
                            "skill": skill.name,
                            "source": source.id,
                            "status": "provenance_only",
                            "current_commit": head,
                            "changed": [],
                            "impact": "该来源只保留来源证据，不参与更新候选、许可证吸收或接受基线推进。",
                            "automatic_action": "保留登记与最近观测提交；跳过许可证变化和内容吸收。",
                            "approval_required": False,
                        }
                    elif head == source.accepted_commit:
                        row = {"skill": skill.name, "source": source.id, "status": "up_to_date", "current_commit": head, "changed": []}
                    elif candidate := candidates.get(
                        (skill.name, source.id, source.accepted_commit, str(head).lower())
                    ):
                        row = {
                            "skill": skill.name,
                            "source": source.id,
                            "status": "awaiting_approval",
                            "current_commit": head,
                            "changed": [],
                            "review_workspace": candidate["workspace"],
                            "candidate_finalized_at": candidate["finalized_at"],
                            "review_source_count": candidate["source_count"],
                            "approval_required": True,
                        }
                    elif (
                        source_state.get("last_reviewed_commit") == head
                        and source_state.get("reviewed_against_accepted_commit") == source.accepted_commit
                        and source_state.get("last_reviewed_release_tag") == release_tag
                    ):
                        row = {"skill": skill.name, "source": source.id, "status": "already_reviewed", "current_commit": head, "changed": []}
                    else:
                        comparison_base = None
                        reviewed_commit = source_state.get("last_reviewed_commit")
                        if (
                            source_state.get("reviewed_against_accepted_commit") == source.accepted_commit
                            and source_state.get("last_reviewed_release_tag") == release_tag
                            and isinstance(reviewed_commit, str)
                            and SHA_PATTERN.fullmatch(reviewed_commit)
                            and git(mirror.local_path, ["merge-base", "--is-ancestor", reviewed_commit, head]).returncode == 0
                        ):
                            comparison_base = reviewed_commit
                        diff = source_diff(mirror.local_path, source, head, comparison_base=comparison_base)
                        row = {"skill": skill.name, "source": source.id, "current_commit": head, **diff}
                        if diff["status"] == "no_relevant_change":
                            source_state["last_reviewed_commit"] = head
                            source_state["last_reviewed_release_tag"] = release_tag
                            source_state["reviewed_against_accepted_commit"] = source.accepted_commit
                            source_state["last_disposition"] = "no-impact"
                            source_state["last_reviewed_at"] = now
                            state["history"].append(
                                {
                                    "source": source.id,
                                    "commit": head,
                                    "release_tag": release_tag,
                                    "accepted_baseline": source.accepted_commit,
                                    "disposition": "no-impact",
                                    "reviewed_at": now,
                                    "automatic": True,
                                }
                            )
            except (OSError, RuntimeError, subprocess.TimeoutExpired) as exc:
                row = {"skill": skill.name, "source": source.id, "status": "source_check_failed",
                       "current_commit": None, "changed": [],
                       "error": f"{type(exc).__name__}: {exc}"}
            if row["status"] in DIAGNOSTIC_STATUSES:
                row.update(diagnose_report_row(row, source, mirror))
            row["tracking"] = mirror.tracking
            if mirror.tracking == "stable_tags" and row["status"] not in CHECK_ERROR_STATUSES:
                row["current_release_tag"] = release_tag
            observed_commit = row.get("current_commit")
            if isinstance(observed_commit, str) and SHA_PATTERN.fullmatch(observed_commit.lower()):
                source_state["last_seen_commit"] = observed_commit.lower()
                source_state["last_seen_at"] = now
            source_state["last_check_attempt_at"] = now
            source_state["last_check_status"] = row["status"]
            if mirror_results is not None or mirror_refresh_exit_code is not None:
                source_state["last_remote_check_attempt_at"] = now
                source_state["last_remote_check_status"] = row["status"] if refresh_result else "mirror_blocked"
            # A local report cannot establish that the remote was successfully checked.
            if row["status"] not in CHECK_ERROR_STATUSES:
                source_state["last_local_check_at"] = now
                if refresh_result and refresh_result.get("status") in SUCCESSFUL_MIRROR_REFRESH_STATUSES:
                    source_state["last_successful_check_at"] = now
                    source_state["last_successful_check_commit"] = observed_commit
            row.update({
                "skill_key": f"{source_scope}:{skill.name}",
                "source_scope": source_scope,
                "accepted_commit": source.accepted_commit,
                "accepted_upstream_path": source.accepted_upstream_path,
                "upstream_path": source.upstream_path,
                "registry_review_date": skill.last_review_date,
                "accepted_at": source.accepted_at or None,
                "last_check_attempt_at": now,
                "last_remote_check_attempt_at": source_state.get("last_remote_check_attempt_at"),
                "last_remote_check_status": source_state.get("last_remote_check_status"),
                "last_successful_check_at": source_state.get("last_successful_check_at"),
                "last_successful_check_commit": source_state.get("last_successful_check_commit"),
                "last_local_check_at": source_state.get("last_local_check_at"),
                **latest_review_metadata(source, source_state),
                "adopted": list(source.adopted),
                "excluded": list(source.excluded),
                "local_digest": local_digest,
                "accepted_local_digest": source.accepted_local_digest or None,
            })
            rows.append(row)

    referenced_mirror_ids = {
        source.mirror_id
        for skill in skills
        for source in skill.sources
    }
    unreferenced_mirror_failures: list[dict[str, Any]] = []
    if mirror_results:
        for mirror_id, refresh_result in sorted(mirror_results.items()):
            if (
                mirror_id in referenced_mirror_ids
                or refresh_result.get("status") in SUCCESSFUL_MIRROR_REFRESH_STATUSES
            ):
                continue
            mirror = mirrors.get(mirror_id)
            if mirror is None:
                continue
            failure = {
                "mirror": mirror_id,
                "status": "mirror_blocked",
                "mirror_status": refresh_result.get("status"),
                "current_commit": refresh_result.get("local_head") or refresh_result.get("after_head"),
                "error": refresh_result.get("error") or refresh_result.get("remote_error"),
                "mirror_details": mirror_result_details(refresh_result),
            }
            failure.update(diagnose_report_row(failure, None, mirror))
            unreferenced_mirror_failures.append(failure)

    counts = dict(Counter(row["status"] for row in rows))
    coverage_gaps = list((preflight_validation or {}).get("coverage_gaps", []))
    missing_skills = list((preflight_validation or {}).get("missing_skills", []))
    coverage_gap_count = int((preflight_validation or {}).get("coverage_gap_count", 0))
    source_check_error_count = sum(
        1
        for row in rows
        if row["status"] in CHECK_ERROR_STATUSES
        and not (
            mirror_manager_error
            and row.get("mirror_status") == "mirror_manager_failed"
        )
    )
    unreferenced_check_error_count = sum(
        1
        for row in unreferenced_mirror_failures
        if not (
            mirror_manager_error
            and row.get("mirror_status") == "mirror_manager_failed"
        )
    )
    check_error_count = (
        source_check_error_count
        + unreferenced_check_error_count
        + len(candidate_conflicts)
        + (1 if mirror_manager_error else 0)
        + coverage_gap_count
    )
    awaiting_groups = {
        (row["skill"], str(row.get("review_workspace", "")))
        for row in rows
        if row["status"] == "awaiting_approval"
    }
    payload = {
        "schema_version": 1,
        "date": date,
        "generated_at": now,
        "report_fresh": True,
        "report_complete": check_error_count == 0,
        "source_count": len(rows),
        "awaiting_approval_skill_count": len(awaiting_groups),
        "candidate_conflict_count": len(candidate_conflicts),
        "candidate_conflicts": candidate_conflicts,
        "check_error_count": check_error_count,
        "preflight_status": (preflight_validation or {}).get("status"),
        "registry_coverage_gap_count": coverage_gap_count,
        "registry_coverage_gaps": coverage_gaps,
        "registry_missing_skills": missing_skills,
        "counts": counts,
        "sources": rows,
        "source_scope": source_scope,
        "local_skills": local_skills,
        "unreferenced_mirror_failure_count": len(unreferenced_mirror_failures),
        "unreferenced_mirror_failures": unreferenced_mirror_failures,
    }
    if mirror_manager_error:
        payload["mirror_manager_error"] = mirror_manager_error
    if mirror_refresh_exit_code is not None:
        payload["mirror_refresh_exit_code"] = mirror_refresh_exit_code
    run_root = reports_root / date
    write_json(run_root / "summary.json", payload)
    write_json(state_path, state)

    md = [
        f"# 自建技能上游周检 {date}",
        "",
        f"- 已登记来源：{len(rows)}",
        f"- 等待收益评估：{counts.get('review_required', 0)}",
        f"- 等待逐项批准（技能）：{len(awaiting_groups)}",
        f"- 许可证复核：{counts.get('license_review_required', 0)}",
        f"- 仅保留来源证据：{counts.get('provenance_only', 0)}",
        f"- 登记覆盖缺口：{coverage_gap_count}",
        f"- 检查异常：{check_error_count}",
        *(
            [f"- 镜像刷新退出码：{mirror_refresh_exit_code}"]
            if mirror_refresh_exit_code is not None
            else []
        ),
        *(
            [f"- 镜像管理器全局错误：{markdown_report_text(mirror_manager_error)}"]
            if mirror_manager_error
            else []
        ),
        "",
        "| 本地技能 | 来源 | 状态 | 当前提交 | 变更文件数 |",
        "| --- | --- | --- | --- | ---: |",
    ]
    for row in rows:
        current = row.get("current_commit") or "-"
        md.append(f"| `{row['skill']}` | `{row['source']}` | `{row['status']}` | `{current[:12]}` | {len(row.get('changed', []))} |")

    md.extend(["", "## 检查、审核与接受基线", "",
               "成功检查时间只来自远端刷新及来源比较成功；本地快照检查不推进该时间。旧状态没有记录时显示未知。", "",
               "| 来源 | 最近成功检查（UTC） | 最近审核提交 / 结论 / 时间 | 实际接受提交 |",
               "| --- | --- | --- | --- |"])
    for row in rows:
        review = " / ".join(str(row.get(key) or "未知") for key in
                            ("last_reviewed_commit", "last_disposition", "last_reviewed_at"))
        if row.get("review_order_uncertain"):
            review += "（历史审核时间未知，先后待核）"
        acceptance = row["accepted_commit"] + " / " + (row.get("accepted_at") or "接受时间未知")
        md.append(f"| `{row['source']}` | {row['last_successful_check_at'] or '未知'} | {review} | {acceptance} |")
    md.extend(["", f"- 本地覆盖：{source_scope}，已登记技能 {len(local_skills)} 个；其中无确认上游 {sum(item['status'] == 'none' for item in local_skills)} 个。",
               "- 已吸收说明、当前本地摘要和已接受本地摘要见 summary.json；摘要变化只供人工复核，不自动判定能力退化。"])

    awaiting_rows = [row for row in rows if row["status"] == "awaiting_approval"]
    if awaiting_rows:
        md.extend(["", "## 等待逐项批准", ""])
        grouped_rows: dict[tuple[str, str], list[dict[str, Any]]] = {}
        for row in awaiting_rows:
            key = (row["skill"], str(row["review_workspace"]))
            grouped_rows.setdefault(key, []).append(row)
        for (skill_name, workspace), group in grouped_rows.items():
            md.extend(
                [
                    f"### `{skill_name}`",
                    "",
                    "- 上游来源："
                    + "；".join(
                        f"`{row['source']}` @ `{row['current_commit']}`" for row in group
                    ),
                    f"- 审核目录：`{markdown_report_text(workspace)}`",
                    "- 候选性质：这是从正式本地技能复制后形成的隔离可选升级草稿，不是新安装的技能。",
                    "- 正式技能：正式本地技能仍保持原样并可继续使用；候选不会在批准前覆盖它。",
                    "- 对比范围：针对性对比评测只衡量本次拟议行为，不是对技能全部能力的综合评分。",
                    "- 分数解释：旧版在这些用例上得分较低，只说明它未覆盖拟议行为，不能证明旧技能整体失效或不可用。",
                    "- 当前动作：保留已定稿候选并等待该技能的明确批准；未修改 accepted_commit 或 last_reviewed_commit。",
                    "",
                ]
            )

    diagnostic_rows = [row for row in rows if row["status"] in DIAGNOSTIC_STATUSES]
    if (
        diagnostic_rows
        or unreferenced_mirror_failures
        or candidate_conflicts
        or mirror_manager_error
        or coverage_gaps
    ):
        md.extend(["", "## 异常详情与修复计划", ""])
        if coverage_gaps:
            missing_text = "、".join(f"`{name}`" for name in missing_skills) or markdown_report_text(
                "；".join(str(value) for value in coverage_gaps)
            )
            md.extend(
                [
                    "### 技能来源登记覆盖缺口",
                    "",
                    f"- 问题：本地技能未进入集中登记：{missing_text}。",
                    "- 影响：本次仍检查所有已正式登记的 confirmed 来源，但未登记技能不在周检范围内，不能据此宣称全部本地技能均已覆盖。",
                    "- 已自动处理：保存 preflight-validation.json，继续刷新镜像并生成完整 mirror-results.json 与 summary.json；未发现或登记新来源。",
                    "- 用户批准：补登记前需要按来源身份规则复核；只读调查不需要批准，写入正式登记需用户确认相应范围。",
                    "",
                    "修复步骤：",
                    "",
                    "1. 逐个核对缺失技能是否已有 confirmed 来源证据；没有确认来源时登记为 none。",
                    "2. 候选来源只写入 source-audit.md，不因功能相似直接确认为上游。",
                    "3. 用户确认登记范围后更新 skill-sources.toml，定向 render 和 validate，再重跑 weekly-run。",
                    "",
                ]
            )
        if mirror_manager_error:
            md.extend(
                [
                    "### 镜像管理器全局异常",
                    "",
                    f"- 问题：镜像管理器未返回完整的逐镜像结果。原始错误：{markdown_report_text(mirror_manager_error)}",
                    "- 影响：本次所有缺失结果的来源均被阻止，不能据本地旧镜像生成新结论或候选。",
                    "- 已自动处理：保留顶层错误，并把缺失结果的镜像标记为 mirror_manager_failed；其他已有逐镜像结果仍单独处理。",
                    "- 用户批准：当前安全步骤不需要。只读诊断和按原配置重试不改变技能源码或接受基线。",
                    "",
                    "修复步骤：",
                    "",
                    "1. 查看 mirror-results.json 中的顶层错误、退出码和标准错误，定位登记表加载、进程启动、JSON 解析或总超时阶段。",
                    "2. 单独运行 manage_repo_mirrors.py check，确认能否生成逐镜像 JSON。",
                    "3. 修复对应配置或运行环境后重跑 weekly-run；不得把缺失结果解释为无更新。",
                    "",
                ]
            )
        for row in candidate_conflicts:
            approval = "需要" if row["approval_required"] else "当前安全步骤不需要"
            md.extend(
                [
                    f"### 技能 `{row['skill']}` - 多候选冲突",
                    "",
                    f"- 候选目录：{'；'.join(f'`{markdown_report_text(path)}`' for path in row['workspaces'])}",
                    f"- 问题：{markdown_report_text(row['problem'])}",
                    f"- 影响：{markdown_report_text(row['impact'])}",
                    f"- 已自动处理：{markdown_report_text(row['automatic_action'])}",
                    f"- 用户批准：{approval}。{markdown_report_text(row['approval_reason'])}",
                    "",
                    "修复步骤：",
                    "",
                ]
            )
            for index, step in enumerate(row["repair_plan"], start=1):
                md.append(f"{index}. {markdown_report_text(step)}")
            md.append("")
        for row in unreferenced_mirror_failures:
            approval = "需要" if row["approval_required"] else "当前安全步骤不需要"
            md.extend(
                [
                    f"### 镜像 `{row['mirror']}` - `{row['mirror_status']}`",
                    "",
                    f"- 问题：{markdown_report_text(row['problem'])}",
                    f"- 影响：{markdown_report_text(row['impact'])}",
                    f"- 已自动处理：{markdown_report_text(row['automatic_action'])}",
                    f"- 用户批准：{approval}。{markdown_report_text(row['approval_reason'])}",
                    "",
                    "修复步骤：",
                    "",
                ]
            )
            for index, step in enumerate(row["repair_plan"], start=1):
                md.append(f"{index}. {markdown_report_text(step)}")
            md.append("")
        for row in diagnostic_rows:
            approval = "需要" if row["approval_required"] else "当前安全步骤不需要"
            md.extend(
                [
                    f"### `{row['skill']}` / `{row['source']}` - `{row['status']}`",
                    "",
                    f"- 问题：{markdown_report_text(row['problem'])}",
                    f"- 影响：{markdown_report_text(row['impact'])}",
                    f"- 已自动处理：{markdown_report_text(row['automatic_action'])}",
                    f"- 用户批准：{approval}。{markdown_report_text(row['approval_reason'])}",
                    "",
                    "修复步骤：",
                    "",
                ]
            )
            for index, step in enumerate(row["repair_plan"], start=1):
                md.append(f"{index}. {markdown_report_text(step)}")
            md.append("")
    md.extend(
        [
            "",
            "## 审核门",
            "",
            "`review_required` 只表示上游相关文件发生变化，不表示本地技能应该更新。候选修改必须在隔离目录完成旧版/新版对比和回归测试，并经用户逐项批准。",
        ]
    )
    (run_root / "summary.md").write_text("\n".join(md).rstrip() + "\n", encoding="utf-8", newline="\n")
    return payload


def tree_hash(root: Path) -> str:
    digest = hashlib.sha256()
    for path in sorted(item for item in root.rglob("*") if item.is_file()):
        digest.update(path.relative_to(root).as_posix().encode("utf-8"))
        digest.update(path.read_bytes())
    return digest.hexdigest()


def local_skill_digest(root: Path) -> str:
    """Stable review signal, excluding generated provenance pages and tool caches."""
    digest = hashlib.sha256()
    for path in sorted(item for item in root.rglob("*") if item.is_file()):
        relative = path.relative_to(root)
        if any(part in {".git", "__pycache__", ".pytest_cache", ".mypy_cache"} for part in relative.parts):
            continue
        if relative.as_posix() == "references/upstream-sources.md" or path.suffix in {".pyc", ".pyo"}:
            continue
        digest.update(relative.as_posix().encode("utf-8") + b"\0")
        digest.update(hashlib.sha256(path.read_bytes()).digest())
    return digest.hexdigest()


def file_hash(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def current_awaiting_candidate_workspaces(
    reports_root: Path,
    skill_name: str,
    skills: list[SkillRecord],
    mirrors: dict[str, MirrorRecord],
    exclude_workspace: Path | None = None,
) -> list[Path]:
    excluded = exclude_workspace.resolve() if exclude_workspace else None
    workspaces: list[Path] = []
    skill = next((record for record in skills if record.name == skill_name), None)
    if skill is None:
        return workspaces
    if not reports_root.is_dir():
        return workspaces
    for date_root in reports_root.iterdir():
        skill_root = date_root / skill_name
        if not skill_root.is_dir():
            continue
        for context_path in skill_root.glob("*/review-context.json"):
            workspace = context_path.parent.resolve()
            if excluded is not None and workspace == excluded:
                continue
            try:
                context = json.loads(context_path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                continue
            if context.get("candidate_status") != "awaiting_approval":
                continue
            try:
                validate_finalized_review_integrity(context, workspace)
                validate_review_source_contexts_current(skill, mirrors, context)
            except ValueError:
                continue
            workspaces.append(workspace)
    return sorted(workspaces)


def prepare_review(
    skills: list[SkillRecord],
    mirrors: dict[str, MirrorRecord],
    skills_root: Path,
    reports_root: Path,
    date: str,
    skill_name: str,
    source_id: str,
    expected_commit: str,
    additional_sources: list[tuple[str, str]] | None = None,
) -> dict[str, Any]:
    skill = next((record for record in skills if record.name == skill_name), None)
    if not skill:
        raise ValueError(f"Unknown skill: {skill_name}")
    existing_candidates = current_awaiting_candidate_workspaces(
        reports_root,
        skill_name,
        skills,
        mirrors,
    )
    if existing_candidates:
        return {
            "status": "blocked_existing_skill_candidate",
            "skill": skill_name,
            "existing_workspaces": [str(path) for path in existing_candidates],
        }
    sources_by_id = {record.id: record for record in skill.sources}
    requested_sources = [(source_id, expected_commit), *(additional_sources or [])]
    seen_sources: set[str] = set()
    prepared_sources: list[tuple[SourceRecord, MirrorRecord, str]] = []
    for requested_source_id, requested_commit in requested_sources:
        if requested_source_id in seen_sources:
            raise ValueError(f"Duplicate prepare-review source: {requested_source_id}")
        seen_sources.add(requested_source_id)
        source = sources_by_id.get(requested_source_id)
        if source is None:
            raise ValueError(f"Unknown source for {skill_name}: {requested_source_id}")
        mirror = mirrors[source.mirror_id]
        health = inspect_mirror(mirror)
        if health["status"] != "healthy":
            return {
                "status": f"blocked_{health['status']}",
                "skill": skill_name,
                "source": requested_source_id,
            }
        head = health["head"]
        requested_commit = requested_commit.lower()
        if not SHA_PATTERN.fullmatch(requested_commit) or head != requested_commit:
            return {
                "status": "blocked_stale_report",
                "skill": skill_name,
                "source": requested_source_id,
                "expected_commit": requested_commit,
                "current_commit": head,
            }
        diff_status = source_diff(mirror.local_path, source, head)
        if diff_status["status"] != "review_required":
            return {
                "status": f"blocked_{diff_status['status']}",
                "skill": skill_name,
                "source": requested_source_id,
                "current_commit": head,
            }
        prepared_sources.append((source, mirror, head))

    skill_root = skills_root / skill_name
    repo_root_result = git(skills_root, ["rev-parse", "--show-toplevel"])
    if repo_root_result.returncode != 0:
        raise RuntimeError(repo_root_result.stderr.strip() or "Unable to find skills git repository.")
    target_status = git(skills_root, ["status", "--porcelain", "--", skill_name])
    if target_status.stdout.strip():
        return {"status": "blocked_dirty_target", "skill": skill_name, "details": target_status.stdout.splitlines()}

    workspace = reports_root / date / skill_name / source_id
    if workspace.exists():
        return {"status": "workspace_exists", "workspace": str(workspace)}
    old_skill = workspace / "old_skill"
    candidate_skill = workspace / "candidate_skill"
    old_skill.parent.mkdir(parents=True, exist_ok=True)
    shutil.copytree(skill_root, old_skill)
    shutil.copytree(skill_root, candidate_skill)
    additional_contexts: list[dict[str, Any]] = []
    additional_evidence: list[str] = []
    for index, (source, mirror, head) in enumerate(prepared_sources):
        pathspecs = source_tracked_pathspecs(source)
        diff = git(
            mirror.local_path,
            ["diff", "--find-renames", source.accepted_commit, head, "--", *pathspecs],
            timeout=60,
        )
        if diff.returncode != 0:
            shutil.rmtree(workspace)
            return {"status": "blocked_diff_failed", "skill": skill_name, "source": source.id}
        evidence_name = "upstream.diff" if index == 0 else f"upstream-additional-{index}.diff"
        (workspace / evidence_name).write_text(diff.stdout, encoding="utf-8", newline="\n")
        if index > 0:
            additional_contexts.append(
                {
                    "source": source.id,
                    "accepted_commit": source.accepted_commit,
                    "accepted_upstream_path": source.accepted_upstream_path,
                    "upstream_path": source.upstream_path,
                    "path_migration_commit": source.path_migration_commit,
                    "current_upstream_commit": head,
                    "tracking": mirror.tracking,
                    "current_release_tag": inspect_mirror(mirror).get("release_tag"),
                    "source_identity": source_identity_payload(source),
                }
            )
            additional_evidence.append(evidence_name)
    primary_source, _, primary_head = prepared_sources[0]
    context = {
        "schema_version": 1,
        "skill": skill_name,
        "source": source_id,
        "accepted_commit": primary_source.accepted_commit,
        "accepted_upstream_path": primary_source.accepted_upstream_path,
        "upstream_path": primary_source.upstream_path,
        "path_migration_commit": primary_source.path_migration_commit,
        "current_upstream_commit": primary_head,
        "tracking": prepared_sources[0][1].tracking,
        "current_release_tag": inspect_mirror(prepared_sources[0][1]).get("release_tag"),
        "source_identity": source_identity_payload(primary_source),
        "additional_sources": additional_contexts,
        "additional_review_evidence": additional_evidence,
        "local_tree_hash": tree_hash(skill_root),
        "old_skill_tree_hash": tree_hash(old_skill),
        "created_at": datetime.now(timezone.utc).isoformat(),
        "approval_required": True,
        "candidate_status": "draft",
    }
    write_json(workspace / "review-context.json", context)
    (workspace / "benefit-assessment.md").write_text(
        "# 收益评估\n\n状态：待评估\n\n## 可证明收益\n\n## 风险与许可证\n\n## 建议\n",
        encoding="utf-8",
        newline="\n",
    )
    (workspace / "test-report.md").write_text(
        "# 测试报告\n\n状态：未运行\n\n## 旧版\n\n## 候选版\n\n## 回归结论\n",
        encoding="utf-8",
        newline="\n",
    )
    (workspace / "candidate.patch").write_text("", encoding="utf-8", newline="\n")
    return {"status": "prepared", "workspace": str(workspace), **context}


def load_review_context(workspace: Path) -> dict[str, Any]:
    path = workspace / "review-context.json"
    if not path.is_file():
        raise ValueError(f"Review context missing: {path}")
    return json.loads(path.read_text(encoding="utf-8"))


def candidate_patch(workspace: Path, skill_name: str) -> tuple[str, str]:
    diff = git(workspace, ["diff", "--no-index", "--binary", "--", "old_skill", "candidate_skill"], timeout=120)
    if diff.returncode not in {0, 1}:
        raise RuntimeError(diff.stderr.strip() or "Unable to generate candidate patch.")
    patch = diff.stdout.replace("a/old_skill/", f"a/{skill_name}/").replace(
        "b/candidate_skill/", f"b/{skill_name}/"
    )
    digest = hashlib.sha256(patch.encode("utf-8")).hexdigest()
    return patch, digest


def verify_review_is_current(
    skills: list[SkillRecord],
    mirrors: dict[str, MirrorRecord],
    skills_root: Path,
    workspace: Path,
    skill_name: str,
    source_id: str,
) -> tuple[SkillRecord, SourceRecord, dict[str, Any]]:
    skill = next((record for record in skills if record.name == skill_name), None)
    if not skill:
        raise ValueError(f"Unknown skill: {skill_name}")
    context = load_review_context(workspace)
    if context.get("skill") != skill_name or context.get("source") != source_id:
        raise ValueError("Review context does not match the requested skill/source.")
    sources_by_id = {record.id: record for record in skill.sources}
    validate_review_source_contexts_current(skill, mirrors, context)
    source = sources_by_id.get(source_id)
    if source is None:
        raise ValueError(f"Unknown source for {skill_name}: {source_id}")
    target = skills_root / skill_name
    status = git(skills_root, ["status", "--porcelain", "--", skill_name])
    if status.stdout.strip():
        raise ValueError("Target skill has uncommitted changes.")
    if tree_hash(target) != context.get("local_tree_hash"):
        raise ValueError("Target skill changed after candidate preparation.")
    old_skill = workspace / "old_skill"
    if not old_skill.is_dir() or tree_hash(old_skill) != context.get("old_skill_tree_hash"):
        raise ValueError("Old-skill snapshot changed after candidate preparation.")
    return skill, source, context


def finalize_review(
    skills: list[SkillRecord],
    mirrors: dict[str, MirrorRecord],
    skills_root: Path,
    workspace: Path,
    skill_name: str,
    source_id: str,
    gates: dict[str, bool],
) -> dict[str, Any]:
    resolved_workspace = workspace.resolve()
    if len(resolved_workspace.parents) < 3:
        raise ValueError("Review workspace is not inside the expected reports hierarchy.")
    reports_root = resolved_workspace.parents[2]
    existing_candidates = current_awaiting_candidate_workspaces(
        reports_root,
        skill_name,
        skills,
        mirrors,
        exclude_workspace=resolved_workspace,
    )
    if existing_candidates:
        return {
            "status": "blocked_existing_skill_candidate",
            "skill": skill_name,
            "existing_workspaces": [str(path) for path in existing_candidates],
        }
    _, _, context = verify_review_is_current(
        skills, mirrors, skills_root, workspace, skill_name, source_id
    )
    missing = sorted(name for name in REQUIRED_REVIEW_GATES if gates.get(name) is not True)
    if missing:
        return {"status": "blocked_review_incomplete", "missing_gates": missing}
    assessment = workspace / "benefit-assessment.md"
    test_report = workspace / "test-report.md"
    if not assessment.is_file() or "状态：待评估" in assessment.read_text(encoding="utf-8"):
        return {"status": "blocked_assessment_incomplete"}
    if not test_report.is_file() or "状态：未运行" in test_report.read_text(encoding="utf-8"):
        return {"status": "blocked_tests_incomplete"}
    old_skill = workspace / "old_skill"
    candidate_skill = workspace / "candidate_skill"
    old_hash = tree_hash(old_skill)
    candidate_hash_value = tree_hash(candidate_skill)
    if old_hash == candidate_hash_value:
        return {"status": "blocked_no_candidate_changes"}
    patch, patch_hash = candidate_patch(workspace, skill_name)
    (workspace / "candidate.patch").write_text(patch, encoding="utf-8", newline="\n")
    evidence_paths = {
        "benefit-assessment.md": assessment,
        "test-report.md": test_report,
        "upstream.diff": workspace / "upstream.diff",
    }
    additional_evidence = context.get("additional_review_evidence", [])
    if not isinstance(additional_evidence, list):
        raise ValueError("Review context additional_review_evidence must be a list.")
    for value in additional_evidence:
        name = str(value)
        if not is_safe_repo_path(name) or name in evidence_paths:
            raise ValueError(f"Invalid additional review evidence path: {name}")
        path = workspace / name
        if not path.is_file():
            raise ValueError(f"Additional review evidence is missing: {name}")
        evidence_paths[name] = path
    source_contexts = review_source_contexts(context)
    upstream_evidence_names = ["upstream.diff", *[str(value) for value in additional_evidence]]
    if len(upstream_evidence_names) != len(source_contexts):
        raise ValueError("Each review source must have exactly one upstream diff evidence file.")
    skill = next(record for record in skills if record.name == skill_name)
    sources_by_id = {record.id: record for record in skill.sources}
    for source_context, evidence_name in zip(source_contexts, upstream_evidence_names, strict=True):
        current_source = sources_by_id[str(source_context["source"])]
        mirror = mirrors[current_source.mirror_id]
        pathspecs = source_tracked_pathspecs(current_source)
        diff = git(
            mirror.local_path,
            [
                "diff",
                "--find-renames",
                current_source.accepted_commit,
                str(source_context["current_upstream_commit"]),
                "--",
                *pathspecs,
            ],
            timeout=60,
        )
        if diff.returncode != 0:
            return {
                "status": "blocked_diff_failed",
                "skill": skill_name,
                "source": current_source.id,
            }
        if (workspace / evidence_name).read_text(encoding="utf-8") != diff.stdout:
            return {
                "status": "blocked_upstream_evidence_mismatch",
                "skill": skill_name,
                "source": current_source.id,
                "evidence": evidence_name,
            }
    scope_hash = review_scope_hash(context)
    context.update(
        {
            "candidate_status": "awaiting_approval",
            "candidate_tree_hash": candidate_hash_value,
            "candidate_patch_sha256": patch_hash,
            "review_evidence_sha256": {
                name: file_hash(path) for name, path in evidence_paths.items()
            },
            "review_scope_sha256": scope_hash,
            "finalized_at": datetime.now(timezone.utc).isoformat(),
            "review_gates": gates,
        }
    )
    write_json(workspace / "review-context.json", context)
    return {"status": "awaiting_approval", "workspace": str(workspace), **context}


def apply_review(
    skills: list[SkillRecord],
    mirrors: dict[str, MirrorRecord],
    skills_root: Path,
    workspace: Path,
    skill_name: str,
    source_id: str,
    confirmed: bool,
    approval_note: str,
) -> dict[str, Any]:
    if not confirmed:
        raise ValueError("Refusing to apply without --confirm-approved")
    if not approval_note.strip():
        raise ValueError("A non-empty approval note is required.")
    _, _, context = verify_review_is_current(
        skills, mirrors, skills_root, workspace, skill_name, source_id
    )
    if context.get("candidate_status") != "awaiting_approval":
        raise ValueError("Candidate is not finalized and awaiting approval.")
    validate_finalized_review_integrity(context, workspace)
    candidate_hash_value = tree_hash(workspace / "candidate_skill")
    if candidate_hash_value != context.get("candidate_tree_hash"):
        raise ValueError("Candidate changed after finalization.")
    patch, patch_hash = candidate_patch(workspace, skill_name)
    if patch_hash != context.get("candidate_patch_sha256"):
        raise ValueError("Candidate patch changed after finalization.")
    expected_evidence = context.get("review_evidence_sha256")
    if not isinstance(expected_evidence, dict):
        raise ValueError("Finalized review evidence hashes are missing.")
    for name, expected_hash in expected_evidence.items():
        if not is_safe_repo_path(str(name)):
            raise ValueError(f"Invalid review evidence path: {name}")
        evidence_path = workspace / name
        if not evidence_path.is_file() or file_hash(evidence_path) != expected_hash:
            raise ValueError(f"Review evidence changed after finalization: {name}")
    patch_path = workspace / "candidate.patch"
    patch_path.write_text(patch, encoding="utf-8", newline="\n")
    check = git(skills_root, ["apply", "--check", str(patch_path)], timeout=120)
    if check.returncode != 0:
        raise RuntimeError(check.stderr.strip() or "Candidate patch no longer applies cleanly.")
    applied = git(skills_root, ["apply", str(patch_path)], timeout=120)
    if applied.returncode != 0:
        raise RuntimeError(applied.stderr.strip() or "Candidate patch application failed.")
    target_skill = skills_root / skill_name
    if tree_hash(target_skill) != candidate_hash_value:
        # Git filters may rewrite line endings in the Windows working tree.
        candidate_skill = workspace / "candidate_skill"
        target_files = {
            path.relative_to(target_skill): path
            for path in target_skill.rglob("*")
            if path.is_file()
        }
        candidate_files = {
            path.relative_to(candidate_skill): path
            for path in candidate_skill.rglob("*")
            if path.is_file()
        }
        if set(target_files) != set(candidate_files):
            raise RuntimeError("Applied file set does not match the reviewed candidate.")
        for relative_path, candidate_file in candidate_files.items():
            target_file = target_files[relative_path]
            if file_hash(target_file) != file_hash(candidate_file):
                shutil.copyfile(candidate_file, target_file)
    if tree_hash(target_skill) != candidate_hash_value:
        raise RuntimeError("Applied tree does not match the reviewed candidate.")
    context.update(
        {
            "candidate_status": "applied_pending_retest",
            "approved_at": datetime.now(timezone.utc).isoformat(),
            "approval_note": approval_note,
        }
    )
    write_json(workspace / "review-context.json", context)
    return {"status": "applied_pending_retest", "workspace": str(workspace), **context}


def toml_assignment_value(lines: list[str], key: str) -> Any:
    matches = [line for line in lines if re.match(rf"^\s*{re.escape(key)}\s*=", line)]
    if len(matches) != 1:
        raise ValueError(f"Expected exactly one TOML assignment for {key}.")
    try:
        return tomllib.loads(matches[0])[key]
    except (KeyError, tomllib.TOMLDecodeError) as exc:
        raise ValueError(f"TOML assignment for {key} must fit on one line.") from exc


def update_toml_string_field(
    lines: list[str],
    key: str,
    value: str | None,
    *,
    insert_after: str | None = None,
    required: bool = False,
) -> list[str]:
    updated = list(lines)
    matches = [index for index, line in enumerate(updated) if re.match(rf"^\s*{re.escape(key)}\s*=", line)]
    if len(matches) > 1:
        raise ValueError(f"Duplicate TOML assignment for {key}.")
    if value is None:
        if matches:
            start = matches[0]
            for end in range(start + 1, len(updated) + 1):
                try:
                    parsed = tomllib.loads("\n".join(updated[start:end]))
                except tomllib.TOMLDecodeError:
                    continue
                if set(parsed) == {key}:
                    del updated[start:end]
                    break
            else:
                raise ValueError(f"Unable to isolate TOML assignment for removal: {key}")
        return updated
    rendered = f"{key} = {json.dumps(value, ensure_ascii=False)}"
    if matches:
        updated[matches[0]] = rendered
        return updated
    if required:
        raise ValueError(f"Required TOML assignment is missing: {key}")
    insert_at = len(updated)
    while insert_at > 0 and not updated[insert_at - 1].strip():
        insert_at -= 1
    if insert_after is not None:
        after_matches = [
            index
            for index, line in enumerate(updated)
            if re.match(rf"^\s*{re.escape(insert_after)}\s*=", line)
        ]
        if len(after_matches) == 1:
            insert_at = after_matches[0] + 1
    updated.insert(insert_at, rendered)
    return updated


def update_registry_acceptance_text(
    text: str,
    skill_name: str,
    review_date: str,
    source_updates: dict[str, dict[str, str]],
) -> str:
    tomllib.loads(text)
    lines = text.splitlines()
    skill_starts = [index for index, line in enumerate(lines) if line.strip() == "[[skill]]"]
    matching_sections: list[tuple[int, int]] = []
    for position, start in enumerate(skill_starts):
        end = skill_starts[position + 1] if position + 1 < len(skill_starts) else len(lines)
        first_source = next(
            (index for index in range(start + 1, end) if lines[index].strip() == "[[skill.source]]"),
            end,
        )
        if toml_assignment_value(lines[start + 1 : first_source], "name") == skill_name:
            matching_sections.append((start, end))
    if len(matching_sections) != 1:
        raise ValueError(f"Expected exactly one registry section for skill {skill_name}.")

    start, end = matching_sections[0]
    section = lines[start:end]
    source_starts = [
        index for index, line in enumerate(section) if line.strip() == "[[skill.source]]"
    ]
    header_end = source_starts[0] if source_starts else len(section)
    rebuilt = update_toml_string_field(
        section[:header_end],
        "last_review_date",
        review_date,
        insert_after="last_discovery_date",
    )
    found_sources: set[str] = set()
    for position, source_start in enumerate(source_starts):
        source_end = source_starts[position + 1] if position + 1 < len(source_starts) else len(section)
        source_lines = section[source_start:source_end]
        source_id = str(toml_assignment_value(source_lines, "id"))
        update = source_updates.get(source_id)
        if update is not None:
            found_sources.add(source_id)
            source_lines = update_toml_string_field(
                source_lines,
                "accepted_commit",
                update["accepted_commit"],
                required=True,
            )
            if "accepted_at" in update:
                source_lines = update_toml_string_field(
                    source_lines, "accepted_at", update["accepted_at"], insert_after="accepted_commit",
                )
            if "accepted_local_digest" in update:
                source_lines = update_toml_string_field(
                    source_lines, "accepted_local_digest", update["accepted_local_digest"],
                    insert_after="accepted_commit",
                )
            for redundant_key in (
                "accepted_skill_entry_path",
                "accepted_upstream_path",
                "path_migration_commit",
                "path_migration_evidence",
            ):
                source_lines = update_toml_string_field(source_lines, redundant_key, None)
        rebuilt.extend(source_lines)
    missing_sources = sorted(set(source_updates) - found_sources)
    if missing_sources:
        raise ValueError(f"Reviewed sources are missing from registry: {', '.join(missing_sources)}")

    updated_lines = [*lines[:start], *rebuilt, *lines[end:]]
    updated_text = "\n".join(updated_lines) + ("\n" if text.endswith(("\n", "\r")) else "")
    parsed = tomllib.loads(updated_text)
    matching = [item for item in parsed.get("skill", []) if item.get("name") == skill_name]
    if len(matching) != 1 or matching[0].get("last_review_date") != review_date:
        raise ValueError("Updated registry skill metadata did not round-trip through TOML.")
    parsed_sources = {item.get("id"): item for item in matching[0].get("source", [])}
    for source_id, update in source_updates.items():
        parsed_source = parsed_sources.get(source_id)
        if not isinstance(parsed_source, dict) or parsed_source.get("accepted_commit") != update["accepted_commit"]:
            raise ValueError(f"Updated registry source did not round-trip through TOML: {source_id}")
        if any(
            key in parsed_source
            for key in ("accepted_skill_entry_path", "accepted_upstream_path", "path_migration_commit", "path_migration_evidence")
        ):
            raise ValueError(f"Redundant path migration metadata remains for {source_id}.")
    return updated_text


def atomic_write_bytes(path: Path, payload: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
    temporary = Path(temporary_name)
    try:
        with os.fdopen(descriptor, "wb") as handle:
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
    finally:
        if temporary.exists():
            temporary.unlink()


def restore_file(path: Path, original: bytes | None) -> None:
    if original is None:
        if path.exists():
            path.unlink()
        return
    atomic_write_bytes(path, original)


def completion_transaction_path(workspace: Path) -> Path:
    return workspace / "complete-review-transaction.json"


def write_completion_transaction(
    workspace: Path,
    originals: dict[Path, bytes | None],
) -> Path:
    transaction_path = completion_transaction_path(workspace)
    if transaction_path.exists():
        raise ValueError(
            "An unfinished complete-review transaction already exists; rerun complete-review to recover it."
        )
    payload = {
        "schema_version": 1,
        "status": "prepared",
        "created_at": datetime.now(timezone.utc).isoformat(),
        "files": [
            {
                "path": str(path.resolve()),
                "existed": original is not None,
                "sha256": hashlib.sha256(original or b"").hexdigest(),
                "content_base64": base64.b64encode(original or b"").decode("ascii"),
            }
            for path, original in originals.items()
        ],
    }
    atomic_write_bytes(
        transaction_path,
        (json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n").encode("utf-8"),
    )
    return transaction_path


def recover_completion_transaction(
    workspace: Path,
    allowed_paths: list[Path],
    trigger_error: Exception | None = None,
) -> bool:
    transaction_path = completion_transaction_path(workspace)
    if not transaction_path.is_file():
        return False
    try:
        payload = json.loads(transaction_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise RuntimeError(f"Unable to read complete-review recovery journal: {exc}") from exc
    if payload.get("schema_version") != 1 or payload.get("status") not in {"prepared", "recovery_failed"}:
        raise RuntimeError("Complete-review recovery journal has an unsupported shape or status.")
    raw_files = payload.get("files")
    if not isinstance(raw_files, list):
        raise RuntimeError("Complete-review recovery journal is missing its file snapshots.")
    allowed = {canonical_path_key(path): path for path in allowed_paths}
    snapshots: list[tuple[Path, bytes | None]] = []
    seen: set[str] = set()
    for item in raw_files:
        if not isinstance(item, dict):
            raise RuntimeError("Complete-review recovery journal contains an invalid snapshot.")
        raw_path = Path(str(item.get("path", "")))
        path_key = canonical_path_key(raw_path)
        if path_key not in allowed or path_key in seen:
            raise RuntimeError("Complete-review recovery journal names an unexpected or duplicate path.")
        seen.add(path_key)
        try:
            content = base64.b64decode(str(item.get("content_base64", "")), validate=True)
        except (ValueError, TypeError) as exc:
            raise RuntimeError("Complete-review recovery journal contains invalid base64 data.") from exc
        if hashlib.sha256(content).hexdigest() != str(item.get("sha256", "")).lower():
            raise RuntimeError("Complete-review recovery journal snapshot hash mismatch.")
        existed = item.get("existed")
        if not isinstance(existed, bool):
            raise RuntimeError("Complete-review recovery journal has an invalid existed flag.")
        snapshots.append((allowed[path_key], content if existed else None))
    if seen != set(allowed):
        raise RuntimeError("Complete-review recovery journal does not cover every transaction file.")

    recovery_errors: list[str] = []
    for path, original in reversed(snapshots):
        try:
            restore_file(path, original)
        except OSError as exc:
            recovery_errors.append(f"{path}: {exc}")
    if recovery_errors:
        payload["status"] = "recovery_failed"
        payload["recovery_errors"] = recovery_errors
        payload["recovery_attempted_at"] = datetime.now(timezone.utc).isoformat()
        if trigger_error is not None:
            payload["trigger_error"] = {
                "type": type(trigger_error).__name__,
                "message": str(trigger_error),
            }
        try:
            atomic_write_bytes(
                transaction_path,
                (json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n").encode("utf-8"),
            )
        except OSError:
            pass
        raise RuntimeError(
            "Complete-review recovery failed; the journal was retained. " + " | ".join(recovery_errors)
        )
    transaction_path.unlink()
    return True


def complete_review(
    skills: list[SkillRecord],
    mirrors: dict[str, MirrorRecord],
    registry_path: Path,
    skills_root: Path,
    workspace: Path,
    skill_name: str,
    source_id: str,
    review_date: str,
    retest_confirmed: bool,
) -> dict[str, Any]:
    if not retest_confirmed:
        raise ValueError("Refusing to complete review without --confirm-retest-passed")
    try:
        parsed_date = datetime.strptime(review_date, "%Y-%m-%d")
    except ValueError as exc:
        raise ValueError("Review date must be a valid YYYY-MM-DD date.") from exc
    if parsed_date.strftime("%Y-%m-%d") != review_date:
        raise ValueError("Review date must be a valid YYYY-MM-DD date.")

    reference_path = skills_root / skill_name / "references" / "upstream-sources.md"
    context_path = workspace / "review-context.json"
    if recover_completion_transaction(
        workspace,
        [registry_path, reference_path, context_path],
    ):
        skills = load_sources(registry_path)
    skill = next((record for record in skills if record.name == skill_name), None)
    if skill is None:
        raise ValueError(f"Unknown skill: {skill_name}")
    context = load_review_context(workspace)
    if context.get("skill") != skill_name or context.get("source") != source_id:
        raise ValueError("Review context does not match the requested skill/source.")
    validate_finalized_review_integrity(context, workspace)
    source_contexts = review_source_contexts(context)
    source_context_ids = {str(item["source"]) for item in source_contexts}

    if context.get("candidate_status") == "completed":
        if context.get("completed_review_date") != review_date:
            raise ValueError("Completed review date does not match the prior completion.")
        accepted_entries = context.get("accepted_sources", [])
        if not isinstance(accepted_entries, list):
            raise ValueError("Completed review acceptance evidence is missing.")
        accepted_by_source = {
            str(item.get("source")): item for item in accepted_entries if isinstance(item, dict)
        }
        if set(accepted_by_source) != source_context_ids:
            raise ValueError("Completed review source scope does not match the finalized candidate.")
        current_sources = {record.id: record for record in skill.sources}
        for current_source_id, accepted_entry in accepted_by_source.items():
            current_source = current_sources.get(current_source_id)
            if current_source is None:
                raise ValueError(f"Completed source is no longer registered: {current_source_id}")
            if accepted_entry.get("accepted_at") and current_source.accepted_at != accepted_entry["accepted_at"]:
                raise ValueError(f"Completed source acceptance time drifted: {current_source_id}")
            expected_identity = accepted_entry.get("source_identity")
            if not isinstance(expected_identity, dict):
                raise ValueError(f"Completed source identity is missing: {current_source_id}")
            if source_identity_payload(current_source) != expected_identity:
                raise ValueError(f"Completed source identity drifted after completion: {current_source_id}")
            if current_source.accepted_commit != str(accepted_entry.get("accepted_commit", "")).lower():
                raise ValueError(f"Accepted baseline drifted after completion: {current_source_id}")
            if current_source.accepted_upstream_path != current_source.upstream_path:
                raise ValueError(f"Accepted path is not current after completion: {current_source_id}")
            if current_source.path_migration_commit or current_source.path_migration_evidence:
                raise ValueError(f"Redundant migration metadata remains after completion: {current_source_id}")
        if skill.last_review_date != review_date:
            raise ValueError("Skill review date drifted after completion.")
        if not reference_path.is_file() or reference_path.read_text(encoding="utf-8") != render_skill_reference(skill):
            raise ValueError("Rendered upstream source reference drifted after completion.")
        return {
            "status": "already_completed",
            "workspace": str(workspace),
            "skill": skill_name,
            "accepted_sources": accepted_entries,
        }

    if context.get("candidate_status") != "applied_pending_retest":
        raise ValueError("Candidate is not applied and awaiting retest completion.")
    if not str(context.get("approval_note", "")).strip():
        raise ValueError("Applied review is missing its approval evidence.")
    validate_review_source_contexts_current(skill, mirrors, context)
    candidate_hash_value = str(context.get("candidate_tree_hash", "")).lower()
    target_skill = skills_root / skill_name
    if tree_hash(workspace / "candidate_skill") != candidate_hash_value:
        raise ValueError("Candidate changed after application.")
    if tree_hash(target_skill) != candidate_hash_value:
        raise ValueError("Target skill no longer matches the applied candidate.")

    source_context_by_id = {str(item["source"]): item for item in source_contexts}
    registered_sources = {record.id: record for record in skill.sources}
    if not source_context_ids <= set(registered_sources):
        missing = sorted(source_context_ids - set(registered_sources))
        raise ValueError(f"Reviewed sources are no longer registered: {', '.join(missing)}")

    source_updates: dict[str, dict[str, str]] = {}
    updated_source_records: list[SourceRecord] = []
    accepted_local_digest = local_skill_digest(skills_root / skill_name)
    accepted_at = datetime.now(timezone.utc).isoformat()
    for current_source in skill.sources:
        source_context = source_context_by_id.get(current_source.id)
        if source_context is None:
            updated_source_records.append(current_source)
            continue
        accepted_commit = str(source_context.get("current_upstream_commit", "")).lower()
        if not SHA_PATTERN.fullmatch(accepted_commit):
            raise ValueError(f"Invalid reviewed commit for {current_source.id}.")
        source_update = {"accepted_commit": accepted_commit, "accepted_local_digest": accepted_local_digest,
                         "accepted_at": accepted_at}
        source_updates[current_source.id] = source_update
        updated_source_records.append(
            replace(
                current_source,
                accepted_commit=accepted_commit,
                accepted_local_digest=accepted_local_digest,
                accepted_at=accepted_at,
                accepted_upstream_path=current_source.upstream_path,
                accepted_skill_entry_path="",
                path_migration_commit="",
                path_migration_evidence=(),
            )
        )

    updated_skill = replace(
        skill,
        last_review_date=review_date,
        sources=tuple(updated_source_records),
    )
    updated_skills = [updated_skill if record.name == skill_name else record for record in skills]
    registry_text = registry_path.read_text(encoding="utf-8")
    updated_registry_text = update_registry_acceptance_text(
        registry_text,
        skill_name,
        review_date,
        source_updates,
    )
    validation = validate_registry(
        updated_skills,
        mirrors,
        skills_root,
        skill_name=skill_name,
    )
    if validation["errors"] or validation["coverage_gaps"]:
        raise ValueError(f"Completed registry would be invalid: {validation}")

    accepted_entries = [
        {
            "source": current_source.id,
            "accepted_commit": current_source.accepted_commit,
            "accepted_at": current_source.accepted_at,
            "accepted_upstream_path": current_source.accepted_upstream_path,
            "source_identity": source_identity_payload(current_source),
        }
        for current_source in updated_skill.sources
        if current_source.id in source_context_ids
    ]
    completed_context = dict(context)
    completed_context.update(
        {
            "candidate_status": "completed",
            "completed_at": accepted_at,
            "completed_review_date": review_date,
            "retest_confirmed": True,
            "accepted_sources": accepted_entries,
        }
    )
    context_text = json.dumps(
        completed_context,
        ensure_ascii=False,
        indent=2,
        sort_keys=True,
    ) + "\n"
    originals = {
        registry_path: registry_path.read_bytes(),
        reference_path: reference_path.read_bytes() if reference_path.is_file() else None,
        context_path: context_path.read_bytes(),
    }
    transaction_path = write_completion_transaction(workspace, originals)
    try:
        atomic_write_bytes(registry_path, updated_registry_text.encode("utf-8"))
        atomic_write_bytes(reference_path, render_skill_reference(updated_skill).encode("utf-8"))
        atomic_write_bytes(context_path, context_text.encode("utf-8"))
        reloaded_skills = load_sources(registry_path)
        post_validation = validate_registry(
            reloaded_skills,
            mirrors,
            skills_root,
            require_rendered=True,
            skill_name=skill_name,
        )
        if post_validation["status"] != "ok":
            raise ValueError(f"Completed review failed post-write validation: {post_validation}")
        reloaded_skill = next((record for record in reloaded_skills if record.name == skill_name), None)
        if reloaded_skill != updated_skill:
            raise ValueError("Completed skill or source identity did not persist exactly.")
        stored_context = load_review_context(workspace)
        if stored_context != completed_context:
            raise ValueError("Completed review context did not persist exactly.")
        transaction_path.unlink()
    except Exception as exc:
        recover_completion_transaction(
            workspace,
            [registry_path, reference_path, context_path],
            trigger_error=exc,
        )
        raise
    return {
        "status": "completed",
        "workspace": str(workspace),
        "skill": skill_name,
        "review_date": review_date,
        "accepted_sources": accepted_entries,
        "rendered_skill": skill_name,
    }


def record_review(
    path: Path,
    source: str,
    commit: str,
    accepted_baseline: str,
    disposition: str,
    confirmed: bool,
    release_tag: str | None = None,
) -> dict[str, Any]:
    if not confirmed:
        raise ValueError("Refusing to record review without --confirm-reviewed")
    if disposition not in ALLOWED_DISPOSITIONS:
        raise ValueError(f"Unsupported disposition: {disposition}")
    if not SHA_PATTERN.fullmatch(commit.lower()):
        raise ValueError("Invalid commit")
    if not SHA_PATTERN.fullmatch(accepted_baseline.lower()):
        raise ValueError("Invalid accepted baseline")
    if release_tag is not None and not re.fullmatch(r"v?(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)", release_tag):
        raise ValueError("Invalid stable release tag")
    state = read_state(path)
    now = datetime.now(timezone.utc).isoformat()
    entry = state["sources"].setdefault(source, {})
    entry.update(
        {
            "last_seen_commit": commit.lower(),
            "last_reviewed_commit": commit.lower(),
            "last_reviewed_release_tag": release_tag,
            "reviewed_against_accepted_commit": accepted_baseline.lower(),
            "last_disposition": disposition,
            "last_reviewed_at": now,
        }
    )
    state["history"].append(
        {
            "source": source,
            "commit": commit.lower(),
            "release_tag": release_tag,
            "accepted_baseline": accepted_baseline.lower(),
            "disposition": disposition,
            "reviewed_at": now,
        }
    )
    write_json(path, state)
    return {
        "status": "recorded",
        "source": source,
        "commit": commit.lower(),
        "accepted_baseline": accepted_baseline.lower(),
        "disposition": disposition,
    }


def emit(payload: dict[str, Any], as_json: bool) -> None:
    if as_json:
        print(json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True))
    else:
        print(f"status: {payload.get('status', 'ok')}")
        for key in ("skill_count", "source_count", "confirmed_skill_count", "workspace"):
            if key in payload:
                print(f"{key}: {payload[key]}")
        for error in payload.get("errors", []):
            print(f"error: {error}")
        for gap in payload.get("coverage_gaps", []):
            print(f"coverage_gap: {gap}")
        for warning in payload.get("warnings", []):
            print(f"warning: {warning}")


def invalid_preflight_payload(error: Exception) -> dict[str, Any]:
    return {
        "report_fresh": False,
        "report_complete": False,
        "summary_status": "stale_previous_summary",
        "status": "invalid",
        "skill_count": 0,
        "confirmed_skill_count": 0,
        "source_count": 0,
        "coverage_gap_count": 0,
        "missing_skills": [],
        "coverage_gaps": [],
        "errors": [str(error)],
        "warnings": [],
    }


def main() -> int:
    args = parse_args()
    try:
        if args.command == "record-review":
            payload = record_review(
                args.state.resolve(),
                args.source,
                args.commit,
                args.accepted_baseline,
                args.disposition,
                args.confirm_reviewed,
                args.release_tag,
            )
            emit(payload, args.json)
            return 0

        registry = args.registry.resolve()
        mirrors_registry = args.mirrors_registry.resolve()
        skills_root = args.skills_root.resolve()
        try:
            skills = load_sources(registry)
            mirrors = load_mirrors(mirrors_registry)
        except (
            AttributeError,
            KeyError,
            OSError,
            RuntimeError,
            TypeError,
            ValueError,
            tomllib.TOMLDecodeError,
        ) as exc:
            if args.command in {"report", "weekly-run"}:
                payload = invalid_preflight_payload(exc)
                write_json(
                    args.reports_root.resolve() / args.date / "preflight-validation.json",
                    payload,
                )
                emit(payload, args.json)
                return 2
            raise

        if args.command == "validate":
            payload = validate_registry(
                skills,
                mirrors,
                skills_root,
                args.require_rendered,
                args.skill,
            )
            emit(payload, args.json)
            return 0 if payload["status"] == "ok" else 2
        if args.command == "render":
            validation = validate_registry(skills, mirrors, skills_root, skill_name=args.skill)
            if validation["errors"] or validation["coverage_gaps"]:
                emit(validation, args.json)
                return 2
            payload = render_references(skills, skills_root, args.check, args.skill)
            emit(payload, args.json)
            return 2 if args.check and payload["changed_skills"] else 0
        if args.command in {"report", "weekly-run"}:
            reports_root = args.reports_root.resolve()
            try:
                validation = validate_registry(skills, mirrors, skills_root)
            except (
                AttributeError,
                KeyError,
                OSError,
                RuntimeError,
                TypeError,
                ValueError,
                subprocess.TimeoutExpired,
            ) as exc:
                validation = invalid_preflight_payload(exc)
                write_json(reports_root / args.date / "preflight-validation.json", validation)
                emit(validation, args.json)
                return 2
            write_json(reports_root / args.date / "preflight-validation.json", validation)
            if validation.get("fatal_errors", validation["errors"]):
                validation["report_fresh"] = False
                validation["report_complete"] = False
                validation["summary_status"] = "stale_previous_summary"
                write_json(reports_root / args.date / "preflight-validation.json", validation)
                emit(validation, args.json)
                return 2
            state_path = args.state.resolve() if args.state else reports_root / "state.json"
            refresh_payload = None
            mirror_results = None
            mirror_manager_error = None
            if args.command == "weekly-run":
                refresh_payload = refresh_mirrors(mirrors_registry)
                write_json(reports_root / args.date / "mirror-results.json", refresh_payload)
                mirror_results, mirror_manager_error = normalize_mirror_refresh_results(
                    refresh_payload, mirrors
                )
            payload = build_report(
                skills,
                mirrors,
                reports_root,
                args.date,
                state_path,
                mirror_results=mirror_results,
                mirror_refresh_exit_code=(
                    refresh_payload["exit_code"] if refresh_payload is not None else None
                ),
                mirror_manager_error=mirror_manager_error,
                preflight_validation=validation,
                skills_root=skills_root,
                source_scope=args.source_scope,
            )
            emit(payload, args.json)
            refresh_failed = bool(refresh_payload and refresh_payload["exit_code"] != 0)
            return 2 if refresh_failed or validation["coverage_gaps"] or payload["check_error_count"] else 0
        if args.command == "prepare-review":
            payload = prepare_review(
                skills,
                mirrors,
                skills_root,
                args.reports_root.resolve(),
                args.date,
                args.skill,
                args.source,
                args.expected_commit,
                [(values[0], values[1]) for values in args.additional_source],
            )
            emit(payload, args.json)
            return 0 if payload["status"] == "prepared" else 2
        if args.command == "finalize-review":
            payload = finalize_review(
                skills,
                mirrors,
                skills_root,
                args.workspace.resolve(),
                args.skill,
                args.source,
                {
                    "benefit_confirmed": args.benefit_confirmed,
                    "tests_passed": args.tests_passed,
                    "license_ok": args.license_ok,
                    "risk_reviewed": args.risk_reviewed,
                },
            )
            emit(payload, args.json)
            return 0 if payload["status"] == "awaiting_approval" else 2
        if args.command == "apply-review":
            payload = apply_review(
                skills,
                mirrors,
                skills_root,
                args.workspace.resolve(),
                args.skill,
                args.source,
                args.confirm_approved,
                args.approval_note,
            )
            emit(payload, args.json)
            return 0 if payload["status"] == "applied_pending_retest" else 2
        if args.command == "complete-review":
            payload = complete_review(
                skills,
                mirrors,
                registry,
                skills_root,
                args.workspace.resolve(),
                args.skill,
                args.source,
                args.date,
                args.confirm_retest_passed,
            )
            emit(payload, args.json)
            return 0 if payload["status"] in {"completed", "already_completed"} else 2
        raise ValueError(f"Unsupported command: {args.command}")
    except (
        AttributeError,
        KeyError,
        OSError,
        RuntimeError,
        TypeError,
        ValueError,
        subprocess.TimeoutExpired,
    ) as exc:
        payload = {"status": "error", "error": str(exc)}
        emit(payload, getattr(args, "json", False))
        return 2


if __name__ == "__main__":
    raise SystemExit(main())

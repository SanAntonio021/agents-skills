#!/usr/bin/env python3
from __future__ import annotations

import argparse
import hashlib
import heapq
import json
import os
import re
import sys
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Sequence
from zoneinfo import ZoneInfo


MAX_WARNING_DETAILS = 200
MAX_EXCERPT_CHARS = 240
AUDIT_VERSION = "skill-usage-audit-v7"
DEFAULT_TIMEZONE = "Asia/Shanghai"
AGY_BUDGET_DEFAULT_BYTES = 34060
AGY_BUDGET_BASIS = "agy-1.5.20-acp-20k-token-waterfill-estimate"
AGY_ACP_BASE_BUILTIN_SKILLS = frozenset(
    {"agy-customizations", "antigravity-guide", "conversations", "run-workflow"}
)
AGY_ACP_SWARM_BUILTIN_SKILLS = frozenset({"swarm_monitor", "swarm_pane"})
BRIDGE_MARKERS = (
    "claude-codex-bridge",
    "cross-model-orchestration-workspace",
    "bridge-workspace",
    "bridge_workspace",
    "review-copy",
    "review_copy",
)
SKIP_DIR_NAMES = {".git", "node_modules", "__pycache__", "rescued-skill-materials"}
SKIP_DIR_SUFFIXES = ("-workspace",)
ENGLISH_STOPWORDS = {
    "about",
    "after",
    "agent",
    "agents",
    "also",
    "and",
    "before",
    "check",
    "create",
    "from",
    "into",
    "local",
    "only",
    "skill",
    "skills",
    "that",
    "the",
    "their",
    "this",
    "through",
    "user",
    "when",
    "where",
    "with",
    # Common plan, wrapper, and report vocabulary. These words are too broad
    # to be useful as description-only missed-use evidence on their own.
    "address",
    "built",
    "comment",
    "comments",
    "context",
    "daily",
    "evidence",
    "files",
    "generated",
    "items",
    "notes",
    "output",
    "presentation",
    "presentations",
    "report",
    "reports",
    "request",
    "results",
    "selected",
    "source",
    "summary",
    "template",
    "today",
    "using",
    "workflow",
    "workflows",
    "claude",
    "codex",
    "lark",
    "cc-switch",
    "ssot",
}
CHINESE_STOP_TERMS = {
    "以及",
    "使用",
    "用户",
    "需要",
    "进行",
    "处理",
    "相关",
    "本地",
    "技能",
    "任务",
    "适用于",
    "当用户",
}

FRONTMATTER_PATTERN = re.compile(r"\A---\s*\r?\n(.*?)\r?\n---(?:\r?\n|\Z)", re.DOTALL)
EXPLICIT_DOLLAR_PATTERN = re.compile(r"(?<![\w$])\$([A-Za-z0-9][A-Za-z0-9_:-]*)")
EXPLICIT_SLASH_PATTERN = re.compile(
    r"(?:(?<=^)|(?<=[\s（(]))/([A-Za-z0-9][A-Za-z0-9_:-]*)(?=$|[\s，。；;、）)])",
    re.MULTILINE,
)
SKILL_LINK_PATTERN = re.compile(
    r"(?:^|[/\\])skills[/\\]+([^/\\)\]>'\"\s]+)[/\\]+SKILL\.md\b",
    re.IGNORECASE,
)
URL_PATTERN = re.compile(r"https?://[^\s<>'\"]+", re.IGNORECASE)
EMAIL_PATTERN = re.compile(r"\b[A-Z0-9._%+-]+@[A-Z0-9.-]+\.[A-Z]{2,}\b", re.IGNORECASE)
WINDOWS_PATH_PATTERN = re.compile(
    r"(?<![A-Za-z0-9])(?:[A-Za-z]:[\\/]|\\\\)[^\\/:*?\"<>|\r\n,;，。；、）)\]]+"
    r"(?:[\\/][^\\/:*?\"<>|\r\n,;，。；、）)\]]+)*"
)
POSIX_PATH_PATTERN = re.compile(
    r"(?<![A-Za-z0-9:])/(?:Users|home|tmp|var|etc|mnt|workspace|root)(?:/[^\s<>|\"']+)+",
    re.IGNORECASE,
)
SECRET_PATTERN = re.compile(
    r"(?i)\b(?:sk|api|token|key|secret)[-_]?[A-Za-z0-9]{12,}\b|\bBearer\s+[A-Za-z0-9._~-]+"
)
LONG_ID_PATTERN = re.compile(r"\b[0-9a-f]{24,}\b", re.IGNORECASE)


@dataclass(frozen=True)
class RootSpec:
    root_id: str
    path: Path
    kind: str
    active_hosts: tuple[str, ...] = ()
    completeness_required: bool = True


@dataclass
class SkillInfo:
    key: str
    name: str
    descriptions: set[str] = field(default_factory=set)
    aliases: set[str] = field(default_factory=set)
    locations: list[dict[str, Any]] = field(default_factory=list)
    trigger_terms: list[str] = field(default_factory=list)
    path_aliases: set[str] = field(default_factory=set)


@dataclass
class MessageRecord:
    host: str
    session_id: str
    timestamp: str
    text: str
    source: dict[str, Any]
    message_id: str = ""
    request_id: str = ""
    used_skills: set[str] = field(default_factory=set)


@dataclass(frozen=True)
class AuditWindow:
    start: datetime | None
    end: datetime | None
    timezone: str

    @property
    def kind(self) -> str:
        return "weekly" if self.start is not None and self.end is not None else "all-history"

    def contains(self, value: datetime) -> bool:
        if self.start is not None and value < self.start:
            return False
        if self.end is not None and value >= self.end:
            return False
        return True

    def as_dict(self) -> dict[str, Any]:
        return {
            "kind": self.kind,
            "start": self.start.isoformat() if self.start else None,
            "end": self.end.isoformat() if self.end else None,
            "timezone": self.timezone,
        }


class WarningCollector:
    def __init__(self) -> None:
        self.parse_errors: list[dict[str, Any]] = []
        self.missing_fields: list[dict[str, Any]] = []
        self.non_text_user_records: list[dict[str, Any]] = []
        self.unmapped_requests: list[dict[str, Any]] = []
        self.truncated_user_records: list[dict[str, Any]] = []
        self.parse_error_count = 0
        self.missing_field_count = 0
        self.non_text_user_record_count = 0
        self.unmapped_request_count = 0
        self.truncated_user_record_count = 0

    def parse_error(self, source: dict[str, Any], detail: str) -> None:
        self.parse_error_count += 1
        if len(self.parse_errors) < MAX_WARNING_DETAILS:
            self.parse_errors.append({**source, "detail": detail})

    def missing_field(self, source: dict[str, Any], detail: str) -> None:
        self.missing_field_count += 1
        if len(self.missing_fields) < MAX_WARNING_DETAILS:
            self.missing_fields.append({**source, "detail": detail})

    def non_text_user_record(self, source: dict[str, Any], detail: str) -> None:
        self.non_text_user_record_count += 1
        if len(self.non_text_user_records) < MAX_WARNING_DETAILS:
            self.non_text_user_records.append({**source, "detail": detail})

    def unmapped_request(self, source: dict[str, Any], detail: str) -> None:
        self.unmapped_request_count += 1
        if len(self.unmapped_requests) < MAX_WARNING_DETAILS:
            self.unmapped_requests.append({**source, "detail": detail})

    def truncated_user_record(self, source: dict[str, Any], detail: str) -> None:
        self.truncated_user_record_count += 1
        if len(self.truncated_user_records) < MAX_WARNING_DETAILS:
            self.truncated_user_records.append({**source, "detail": detail})


class CandidateCollector:
    def __init__(self, limit: int) -> None:
        self.limit = limit
        self.per_skill_limit = min(5, limit)
        self.total = 0
        self._sequence = 0
        self._by_skill: dict[str, list[tuple[tuple[int, int], int, dict[str, Any]]]] = defaultdict(list)

    def add(self, item: dict[str, Any]) -> None:
        self.total += 1
        self._sequence += 1
        stable_text = json.dumps(
            [item["skill"], item["host"], item["timestamp"], item["source"]],
            ensure_ascii=False,
            sort_keys=True,
        )
        tie_break = int.from_bytes(hashlib.sha256(stable_text.encode("utf-8")).digest()[:8], "big")
        quality = (int(item["score"]), tie_break)
        entry = (quality, self._sequence, item)
        skill_heap = self._by_skill[item["skill"]]
        if len(skill_heap) < self.per_skill_limit:
            heapq.heappush(skill_heap, entry)
        elif quality > skill_heap[0][0]:
            heapq.heapreplace(skill_heap, entry)

    def items(self) -> list[dict[str, Any]]:
        groups = {
            skill: sorted(
                (entry[2] for entry in skill_heap),
                key=lambda item: (
                    -item["score"],
                    item["timestamp"],
                    item["source"]["path"],
                    item["source"]["line"],
                ),
            )
            for skill, skill_heap in self._by_skill.items()
        }
        skill_order = sorted(
            groups,
            key=lambda skill: (-groups[skill][0]["score"], skill.lower()),
        )
        result: list[dict[str, Any]] = []
        for rank in range(self.per_skill_limit):
            for skill in skill_order:
                if rank < len(groups[skill]):
                    result.append(groups[skill][rank])
                    if len(result) == self.limit:
                        return result
        return result

    @property
    def unique_skills(self) -> int:
        return len(self._by_skill)


def positive_int(value: str) -> int:
    parsed = int(value)
    if parsed < 1:
        raise argparse.ArgumentTypeError("must be a positive integer")
    return parsed


def excerpt_size(value: str) -> int:
    parsed = positive_int(value)
    if parsed > MAX_EXCERPT_CHARS:
        raise argparse.ArgumentTypeError(f"must not exceed {MAX_EXCERPT_CHARS}")
    return parsed


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Read local Codex and Claude history and audit skill usage evidence."
    )
    parser.add_argument("--reports-root", required=True, help="Directory for generated reports.")
    parser.add_argument("--date", required=True, help="Report date in YYYY-MM-DD format.")
    parser.add_argument(
        "--window-start",
        help="Inclusive ISO-8601 start of the usage window. Must be paired with --window-end.",
    )
    parser.add_argument(
        "--window-end",
        help="Exclusive ISO-8601 end of the usage window. Must be paired with --window-start.",
    )
    parser.add_argument(
        "--timezone",
        default=DEFAULT_TIMEZONE,
        help=f"Timezone for naive window values (default: {DEFAULT_TIMEZONE}).",
    )
    parser.add_argument(
        "--count-unit",
        choices=("request",),
        default="request",
        help="Count each skill at most once per user request (default: request).",
    )
    parser.add_argument(
        "--skills-root",
        action="append",
        default=[],
        help="Skill root to inventory. Repeat to use multiple custom roots; overrides defaults.",
    )
    parser.add_argument(
        "--codex-sessions-root",
        action="append",
        default=[],
        help="Codex session root. Repeat for multiple roots; overrides defaults.",
    )
    parser.add_argument(
        "--claude-projects-root",
        action="append",
        default=[],
        help="Claude project history root. Repeat for multiple roots; overrides defaults.",
    )
    parser.add_argument(
        "--claude-telemetry-root",
        action="append",
        default=[],
        help="Claude telemetry root. Repeat for multiple roots; overrides defaults.",
    )
    parser.add_argument(
        "--agy-sessions-root",
        action="append",
        default=[],
        help="Antigravity history root. Repeat for multiple roots; overrides defaults.",
    )
    parser.add_argument(
        "--agy-budget-root",
        help="Optional Antigravity skills root for T3 context budget truncation estimation.",
    )
    parser.add_argument(
        "--agy-budget-display-root",
        help="Optional display path prefix used when estimating T3 Antigravity skill list bytes.",
    )
    parser.add_argument(
        "--agy-budget-builtin-root",
        help="Optional Antigravity builtin skills root included in context budget estimation.",
    )
    parser.add_argument(
        "--agy-skills-config",
        action="append",
        default=[],
        help="Optional skills.json path(s) whose top-level exclude filters Antigravity skills.",
    )
    parser.add_argument(
        "--agy-budget-bytes",
        type=positive_int,
        default=AGY_BUDGET_DEFAULT_BYTES,
        help=f"Empirical Antigravity skills context budget in bytes (default: {AGY_BUDGET_DEFAULT_BYTES}).",
    )
    parser.add_argument(
        "--hygiene-summary",
        help="Optional skill-check summary.json used only to find possible redundancy intersections.",
    )
    parser.add_argument(
        "--max-candidates",
        type=positive_int,
        default=50,
        help="Maximum suspected missed-use candidates in the report (default: 50).",
    )
    parser.add_argument(
        "--excerpt-chars",
        type=excerpt_size,
        default=MAX_EXCERPT_CHARS,
        help=f"Maximum redacted excerpt length (default/max: {MAX_EXCERPT_CHARS}).",
    )
    parser.add_argument("--no-excerpt", action="store_true", help="Do not store message excerpts.")
    parser.add_argument("--json", action="store_true", help="Print summary JSON to stdout.")
    return parser.parse_args(argv)


def parse_iso_datetime(value: str, timezone_name: str) -> datetime:
    normalized = value.strip().replace("Z", "+00:00")
    parsed = datetime.fromisoformat(normalized)
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=ZoneInfo(timezone_name))
    return parsed


def build_audit_window(args: argparse.Namespace) -> AuditWindow:
    if bool(args.window_start) != bool(args.window_end):
        raise ValueError("--window-start and --window-end must be provided together")
    try:
        ZoneInfo(args.timezone)
    except Exception as exc:
        raise ValueError(f"unknown timezone: {args.timezone}") from exc
    if not args.window_start:
        return AuditWindow(None, None, args.timezone)
    start = parse_iso_datetime(args.window_start, args.timezone)
    end = parse_iso_datetime(args.window_end, args.timezone)
    if start >= end:
        raise ValueError("--window-start must be earlier than --window-end")
    return AuditWindow(start, end, args.timezone)


def timestamp_in_window(
    timestamp: str,
    window: AuditWindow,
    warnings: WarningCollector,
    source: dict[str, Any],
    *,
    target: str,
) -> bool:
    if window.start is None:
        return True
    try:
        parsed = parse_iso_datetime(timestamp, window.timezone)
    except (TypeError, ValueError):
        warnings.missing_field(source, f"{target} has an invalid timestamp")
        return False
    return window.contains(parsed)


def normalize_name(value: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", value.lower()).strip("-")


def short_session_ref(session_id: str) -> str:
    return hashlib.sha256(session_id.encode("utf-8", errors="replace")).hexdigest()[:12]


def short_request_ref(session_id: str, request_id: str) -> str:
    return short_session_ref(f"{session_id}:{request_id}")


def source_ref(root: RootSpec, path: Path, line: int) -> dict[str, Any]:
    try:
        relative = path.relative_to(root.path).as_posix()
    except ValueError:
        relative = path.name
    return {"root_id": root.root_id, "path": relative, "line": line}


def redact_text(text: str) -> str:
    cleaned = text.replace("\x00", " ")
    cleaned = URL_PATTERN.sub("<URL>", cleaned)
    cleaned = EMAIL_PATTERN.sub("<EMAIL>", cleaned)
    cleaned = WINDOWS_PATH_PATTERN.sub("<PATH>", cleaned)
    cleaned = POSIX_PATH_PATTERN.sub("<PATH>", cleaned)
    cleaned = SECRET_PATTERN.sub("<SECRET>", cleaned)
    cleaned = LONG_ID_PATTERN.sub("<ID>", cleaned)
    return re.sub(r"\s+", " ", cleaned).strip()


def sanitize_excerpt(text: str, limit: int) -> str:
    return redact_text(text)[:limit]


def sanitize_excerpt_around(text: str, terms: list[str], limit: int) -> str:
    lowered = text.lower()
    positions = [lowered.find(term.lower()) for term in terms]
    positions = [position for position in positions if position >= 0]
    if not positions:
        return sanitize_excerpt(text, limit)
    start = max(0, min(positions) - limit // 3)
    raw = text[start : start + limit * 2]
    cleaned = sanitize_excerpt(raw, limit - (4 if start else 0))
    return f"... {cleaned}" if start else cleaned


def read_frontmatter(path: Path) -> tuple[str, str]:
    text = path.read_text(encoding="utf-8", errors="replace")
    match = FRONTMATTER_PATTERN.match(text)
    if not match:
        return path.parent.name, ""
    name = ""
    description_lines: list[str] = []
    collecting_description = False
    for line in match.group(1).splitlines():
        if re.match(r"^name\s*:", line):
            name = line.split(":", 1)[1].strip().strip("'\"")
            collecting_description = False
            continue
        if re.match(r"^description\s*:", line):
            value = line.split(":", 1)[1].strip()
            collecting_description = value in {"", "|", ">", "|-", ">-"}
            if not collecting_description:
                description_lines.append(value.strip("'\""))
            continue
        if collecting_description and (line.startswith(" ") or line.startswith("\t")):
            description_lines.append(line.strip())
        elif line and not line.startswith((" ", "\t")):
            collecting_description = False
    return name or path.parent.name, " ".join(description_lines).strip()


def should_skip_dir(name: str) -> bool:
    lowered = name.lower()
    return lowered in SKIP_DIR_NAMES or lowered.endswith(SKIP_DIR_SUFFIXES)


def skill_path_allowed(root: RootSpec, relative: Path) -> bool:
    parts = relative.parts
    if not parts or parts[-1].lower() != "skill.md":
        return False
    if root.kind in {"source", "agy_runtime"}:
        return len(parts) == 2
    if root.kind in {"codex_runtime", "claude_runtime", "lark_entity"}:
        return len(parts) == 2 or (len(parts) == 3 and parts[0] in {".system", "codex-primary-runtime"})
    return True


def iter_skill_files(root: RootSpec) -> Iterable[Path]:
    if not root.path.is_dir():
        return
    stack = [root.path]
    seen_real_dirs: set[str] = set()
    while stack:
        directory = stack.pop()
        try:
            real_key = os.path.normcase(os.path.realpath(directory))
            if real_key in seen_real_dirs:
                continue
            seen_real_dirs.add(real_key)
            entries = sorted(os.scandir(directory), key=lambda item: item.name.lower())
        except OSError:
            continue
        for entry in entries:
            path = Path(entry.path)
            try:
                relative = path.relative_to(root.path)
            except ValueError:
                continue
            if entry.is_file(follow_symlinks=True) and entry.name.lower() == "skill.md":
                if skill_path_allowed(root, relative):
                    yield path
            elif entry.is_dir(follow_symlinks=True) and not should_skip_dir(entry.name):
                stack.append(path)


def default_skill_roots(script_path: Path) -> list[RootSpec]:
    user = Path.home()
    authoritative_source = Path(r"D:\BaiduSyncdisk\.agents\skills")
    source_root = authoritative_source if authoritative_source.is_dir() else script_path.absolute().parents[2]
    return [
        RootSpec("source", source_root, "source"),
        RootSpec("codex-runtime", user / ".codex" / "skills", "codex_runtime", ("codex",)),
        RootSpec("claude-runtime", user / ".claude" / "skills", "claude_runtime", ("claude",)),
        RootSpec(
            "agy-runtime",
            user / ".gemini" / "config" / "skills",
            "agy_runtime",
            ("agy",),
            completeness_required=False,
        ),
        RootSpec("lark-entity", user / ".agents" / "skills", "lark_entity", ("codex",)),
        RootSpec("plugin-cache", user / ".codex" / "plugins" / "cache", "plugin_cache", ("codex",)),
    ]


def custom_roots(values: list[str], prefix: str, kind: str) -> list[RootSpec]:
    return [RootSpec(f"{prefix}-{index}", Path(value).expanduser(), kind) for index, value in enumerate(values, 1)]


def custom_skill_roots(values: list[str]) -> list[RootSpec]:
    return [
        RootSpec(
            f"skills-{index}",
            Path(value).expanduser(),
            "custom",
            ("agy", "claude", "codex"),
        )
        for index, value in enumerate(values, 1)
    ]


def split_missing_roots(roots: Iterable[RootSpec]) -> tuple[list[str], list[str]]:
    required: list[str] = []
    optional: list[str] = []
    for root in roots:
        if root.path.is_dir():
            continue
        if root.completeness_required:
            required.append(root.root_id)
        else:
            optional.append(root.root_id)
    return required, optional


def build_inventory(roots: list[RootSpec]) -> tuple[dict[str, SkillInfo], list[str]]:
    inventory: dict[str, SkillInfo] = {}
    missing_roots: list[str] = []
    for root in roots:
        if not root.path.is_dir():
            if root.completeness_required:
                missing_roots.append(root.root_id)
            continue
        for skill_md in iter_skill_files(root):
            name, description = read_frontmatter(skill_md)
            key = normalize_name(name or skill_md.parent.name)
            if not key:
                continue
            skill = inventory.setdefault(key, SkillInfo(key=key, name=name or skill_md.parent.name))
            skill.aliases.update({name.lower(), skill_md.parent.name.lower(), key})
            if ":" in name:
                skill.aliases.add(name.rsplit(":", 1)[1].lower())
            if description:
                skill.descriptions.add(description)
            absolute_alias = os.path.normcase(os.path.abspath(skill_md)).replace("\\", "/").lower()
            relative_alias = skill_md.relative_to(root.path).as_posix().lower()
            skill.path_aliases.update({absolute_alias, relative_alias})
            skill.locations.append(
                {
                    "root_id": root.root_id,
                    "kind": root.kind,
                    "path": skill_md.relative_to(root.path).as_posix(),
                    "line": 1,
                    "active_hosts": list(root.active_hosts),
                }
            )
    for skill in inventory.values():
        skill.locations.sort(key=lambda item: (item["root_id"], item["path"]))
    return inventory, missing_roots


def chinese_ngrams(text: str) -> set[str]:
    terms: set[str] = set()
    for chunk in re.findall(r"[\u4e00-\u9fff]{4,40}", text):
        for size in (6, 5, 4):
            for index in range(0, len(chunk) - size + 1):
                term = chunk[index : index + size]
                if not any(stop in term for stop in CHINESE_STOP_TERMS):
                    terms.add(term)
    return terms


def build_trigger_terms(inventory: dict[str, SkillInfo]) -> None:
    chinese_by_skill: dict[str, set[str]] = {}
    english_by_skill: dict[str, set[str]] = {}
    document_frequency: Counter[str] = Counter()
    english_document_frequency: Counter[str] = Counter()
    all_skill_aliases = {
        normalize_name(alias)
        for skill in inventory.values()
        for alias in skill.aliases
        if normalize_name(alias)
    }
    for key, skill in inventory.items():
        terms = set()
        english: set[str] = set()
        for description in skill.descriptions:
            terms.update(chinese_ngrams(description))
            for token in re.findall(r"[A-Za-z][A-Za-z0-9_-]{3,}", description.lower()):
                normalized = token.replace("_", "-")
                # A reference to another skill is not a description trigger for
                # this skill. The skill's own name remains a strong alias match.
                if (
                    normalized not in ENGLISH_STOPWORDS
                    and normalize_name(normalized) not in all_skill_aliases
                ):
                    english.add(normalized)
        chinese_by_skill[key] = terms
        english_by_skill[key] = english
        document_frequency.update(terms)
        english_document_frequency.update(english)

    for key, skill in inventory.items():
        selected_chinese = sorted(
            (term for term in chinese_by_skill[key] if document_frequency[term] <= 2),
            key=lambda term: (-len(term), document_frequency[term], term),
        )[:24]
        selected_english = sorted(
            (term for term in english_by_skill[key] if english_document_frequency[term] <= 2),
            key=lambda term: (-len(term), term),
        )[:16]
        skill.trigger_terms = selected_chinese + selected_english


def build_alias_map(inventory: dict[str, SkillInfo]) -> dict[str, set[str]]:
    aliases: dict[str, set[str]] = defaultdict(set)
    for key, skill in inventory.items():
        for alias in skill.aliases:
            normalized = normalize_name(alias)
            if normalized:
                aliases[normalized].add(key)
    return aliases


class TriggerMatcher:
    def __init__(self, inventory: dict[str, SkillInfo]) -> None:
        self.alias_to_skills: dict[str, set[str]] = defaultdict(set)
        self.chinese_to_skills: dict[str, set[str]] = defaultdict(set)
        self.english_to_skills: dict[str, set[str]] = defaultdict(set)
        for key, skill in inventory.items():
            for alias in skill.aliases:
                lowered = alias.lower()
                if len(lowered) >= 4:
                    self.alias_to_skills[lowered].add(key)
            for term in skill.trigger_terms:
                if re.fullmatch(r"[\u4e00-\u9fff]+", term):
                    self.chinese_to_skills[term].add(key)
                else:
                    self.english_to_skills[term.lower()].add(key)
        self.alias_pattern = self._compile_terms(self.alias_to_skills, word_boundaries=True)
        self.chinese_pattern = self._compile_terms(self.chinese_to_skills, word_boundaries=False)
        self.english_pattern = self._compile_terms(self.english_to_skills, word_boundaries=True)

    @staticmethod
    def _compile_terms(mapping: dict[str, set[str]], *, word_boundaries: bool) -> re.Pattern[str] | None:
        if not mapping:
            return None
        alternatives = "|".join(re.escape(term) for term in sorted(mapping, key=lambda item: (-len(item), item)))
        if word_boundaries:
            return re.compile(rf"(?<![a-z0-9])(?:{alternatives})(?![a-z0-9])", re.IGNORECASE)
        return re.compile(rf"(?:{alternatives})")

    @staticmethod
    def _matched_terms(pattern: re.Pattern[str] | None, text: str) -> set[str]:
        if pattern is None:
            return set()
        return {match.group(0).lower() for match in pattern.finditer(text)}

    def matches(self, text: str) -> dict[str, tuple[int, list[str]]]:
        lowered = text.lower()
        alias_terms = self._matched_terms(self.alias_pattern, lowered)
        chinese_terms = self._matched_terms(self.chinese_pattern, text)
        english_terms = self._matched_terms(self.english_pattern, lowered)
        aliases_by_skill: dict[str, set[str]] = defaultdict(set)
        chinese_by_skill: dict[str, set[str]] = defaultdict(set)
        english_by_skill: dict[str, set[str]] = defaultdict(set)
        for term in alias_terms:
            for key in self.alias_to_skills.get(term, set()):
                aliases_by_skill[key].add(term)
        for term in chinese_terms:
            for key in self.chinese_to_skills.get(term, set()):
                chinese_by_skill[key].add(term)
        for term in english_terms:
            for key in self.english_to_skills.get(term, set()):
                english_by_skill[key].add(term)

        result: dict[str, tuple[int, list[str]]] = {}
        keys = set(aliases_by_skill) | set(chinese_by_skill) | set(english_by_skill)
        for key in keys:
            if aliases_by_skill[key]:
                chosen_alias = sorted(aliases_by_skill[key], key=lambda item: (-len(item), item))[0]
                result[key] = (100, [chosen_alias])
                continue
            chosen_chinese: list[str] = []
            for term in sorted(chinese_by_skill[key], key=lambda item: (-len(item), item)):
                if not any(term in existing or existing in term for existing in chosen_chinese):
                    chosen_chinese.append(term)
                if len(chosen_chinese) == 3:
                    break
            if len(chosen_chinese) >= 2 or (chosen_chinese and len(chosen_chinese[0]) >= 6):
                result[key] = (sum(len(term) for term in chosen_chinese) * 3, chosen_chinese)
                continue
            chosen_english = sorted(english_by_skill[key], key=lambda item: (-len(item), item))
            if len(chosen_english) >= 2:
                selected = chosen_english[:3]
                result[key] = (sum(len(term) for term in selected), selected)
        return result


def extract_explicit_skills(text: str, aliases: dict[str, set[str]]) -> set[str]:
    text = strip_host_wrappers(text)
    raw_names = set(EXPLICIT_DOLLAR_PATTERN.findall(text))
    raw_names.update(EXPLICIT_SLASH_PATTERN.findall(text))
    raw_names.update(SKILL_LINK_PATTERN.findall(text))
    matched: set[str] = set()
    for raw_name in raw_names:
        matched.update(aliases.get(normalize_name(raw_name), set()))
    return matched


def strip_injected_instruction_block(text: str) -> str:
    """Remove recognized complete host blocks, preserving surrounding requests."""
    for tag, source in (
        ("codex_internal_context", "goal"),
        ("in-app-browser-context", "ambient-ui-state"),
    ):
        text = re.sub(
            rf'<{tag} source="{source}">.*?</{tag}>',
            "", text, flags=re.DOTALL,
        )
    return re.sub(
        r"\A\s*# AGENTS\.md instructions[^\n]*\n\s*<INSTRUCTIONS>.*?</INSTRUCTIONS>",
        "", text, flags=re.IGNORECASE | re.DOTALL,
    )


def strip_host_wrappers(text: str) -> str:
    """Remove known desktop transport wrappers while keeping the real request."""
    text = strip_injected_instruction_block(text)
    text = strip_t3_context_wrappers(text)
    lowered = text.lower()
    if lowered.lstrip().startswith("# files mentioned by the user:"):
        marker = re.search(r"(?im)^\s*## my request:\s*$", text)
        return text[marker.end() :] if marker else ""
    if lowered.lstrip().startswith("# response annotations:"):
        marker = re.search(r"(?im)^\s*## my request:\s*$", text)
        return text[marker.end() :] if marker else ""
    return text


def iter_json_lines(
    path: Path, root: RootSpec, warnings: WarningCollector
) -> Iterable[tuple[int, dict[str, Any]]]:
    try:
        with path.open("r", encoding="utf-8", errors="replace") as handle:
            for line_number, line in enumerate(handle, 1):
                if not line.strip():
                    continue
                source = source_ref(root, path, line_number)
                try:
                    payload = json.loads(line)
                except json.JSONDecodeError as exc:
                    warnings.parse_error(source, f"JSON decode failed at column {exc.colno}")
                    continue
                if isinstance(payload, dict):
                    yield line_number, payload
                elif isinstance(payload, list):
                    for item in payload:
                        if isinstance(item, dict):
                            yield line_number, item
    except OSError as exc:
        warnings.parse_error(source_ref(root, path, 0), f"file read failed: {exc.__class__.__name__}")


def list_history_files(root: RootSpec, suffixes: tuple[str, ...]) -> list[Path]:
    if not root.path.is_dir():
        return []
    files: list[Path] = []
    for path in root.path.rglob("*"):
        if path.is_file() and path.suffix.lower() in suffixes:
            files.append(path)
    return sorted(files, key=lambda item: item.as_posix().lower())


def read_codex_session_metadata(path: Path) -> tuple[str, bool, bool, bool]:
    try:
        with path.open("r", encoding="utf-8", errors="replace") as handle:
            for line in handle:
                if not line.strip():
                    continue
                try:
                    row = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if not isinstance(row, dict) or row.get("type") != "session_meta":
                    continue
                payload = row.get("payload")
                if not isinstance(payload, dict):
                    break
                session_id = str(payload.get("session_id") or payload.get("id") or path.stem)
                is_bridge = context_is_bridge(payload.get("cwd")) or context_is_bridge(
                    payload.get("workspace")
                )
                # Guardian reviews replay agent history as UserMessage records.
                # Identify the host-owned session origin, never quoted prompt text.
                source = payload.get("source")
                subagent = source.get("subagent") if isinstance(source, dict) else None
                is_approval_review = payload.get("thread_source") == "guardian_review" or (
                    isinstance(subagent, dict) and subagent.get("other") == "guardian"
                )
                is_subagent = payload.get("thread_source") == "subagent"
                return session_id, is_bridge, is_approval_review, is_subagent
    except OSError:
        pass
    return path.stem, False, False, False


def codex_message_text(payload: dict[str, Any]) -> str | None:
    value = payload.get("message")
    if isinstance(value, str):
        return value
    content = payload.get("content")
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: list[str] = []
        for item in content:
            if isinstance(item, str):
                parts.append(item)
            elif (
                isinstance(item, dict)
                and str(item.get("type") or "").lower() in {"input_text", "text"}
                and isinstance(item.get("text"), str)
            ):
                parts.append(item["text"])
        return "\n".join(part for part in parts if part)
    return None


def codex_message_has_non_text_content(payload: dict[str, Any]) -> bool:
    for key in ("images", "local_images", "attachments"):
        value = payload.get(key)
        if isinstance(value, list) and value:
            return True
    content = payload.get("content")
    if not isinstance(content, list):
        return False
    non_text_types = {
        "attachment",
        "file",
        "image",
        "image_url",
        "input_file",
        "input_image",
    }
    return any(
        isinstance(item, dict) and item.get("type") in non_text_types
        for item in content
    )


def context_is_bridge(value: Any) -> bool:
    if not isinstance(value, str):
        return False
    lowered = value.replace("\\", "/").lower()
    return any(marker in lowered for marker in BRIDGE_MARKERS)


def add_excerpt(target: dict[str, Any], text: str, args: argparse.Namespace) -> None:
    if not args.no_excerpt:
        target["excerpt"] = sanitize_excerpt(text, args.excerpt_chars)


def build_usage_event(
    *, host: str, kind: str, skill: SkillInfo, message: MessageRecord, detail_text: str, args: argparse.Namespace
) -> dict[str, Any]:
    event = {
        "host": host,
        "kind": kind,
        "skill": skill.name,
        "timestamp": message.timestamp,
        "session_ref": short_session_ref(message.session_id),
        "request_ref": short_request_ref(message.session_id, message.request_id),
        "source": message.source,
    }
    add_excerpt(event, detail_text, args)
    return event


def add_candidates(
    message: MessageRecord,
    inventory: dict[str, SkillInfo],
    matcher: TriggerMatcher,
    explicit: set[str],
    candidates: CandidateCollector,
    args: argparse.Namespace,
) -> None:
    # Codex serializes injected AGENTS instructions as user messages. Remove
    # only their delimited block, preserving a real request appended after it.
    matching_text = strip_host_wrappers(message.text)
    lowered = matching_text.lower()
    if (
        not matching_text.strip()
        or len(matching_text) > 20_000
        or "<skills_instructions>" in lowered
        or "<recommended_plugins>" in lowered
    ):
        return
    excluded = explicit | message.used_skills
    matching_text = redact_text(matching_text)
    for key, match in matcher.matches(matching_text).items():
        if key in excluded:
            continue
        skill = inventory[key]
        skill_hosts = {
            host for loc in skill.locations for host in loc.get("active_hosts", [])
        }
        if skill_hosts and message.host not in skill_hosts:
            continue
        score, terms = match
        positive_terms = [
            term for term in terms if not term_is_negated(matching_text, term)
        ]
        if not positive_terms:
            continue
        candidate = {
            "skill": skill.name,
            "host": message.host,
            "timestamp": message.timestamp,
            "session_ref": short_session_ref(message.session_id),
            "source": message.source,
            "matched_terms": positive_terms,
            "score": score,
            "reason": "技能名或 description 规则命中，但该条用户记录未见对应显式调用证据。",
        }
        if not args.no_excerpt:
            candidate["excerpt"] = sanitize_excerpt_around(matching_text, terms, args.excerpt_chars)
        candidates.add(candidate)


NEGATION_PATTERN = re.compile(
    r"(?:\b(?:do\s+not|don't|does\s+not|did\s+not|without|never|not\s+use|not\s+select|not\s+choose|not\s+modify|not\s+involve|no\s+need)\b|"
    r"(?:不(?:要|用|需|改|涉及|选择|选用)|无需|未要求|没有|禁止))",
    re.IGNORECASE,
)


def term_is_negated(text: str, term: str) -> bool:
    """Return true only when every occurrence is in a nearby negated phrase."""
    matches = list(re.finditer(re.escape(term), text, flags=re.IGNORECASE))
    if not matches:
        return False
    for match in matches:
        before = text[max(0, match.start() - 80) : match.start()]
        before = re.split(r"[。！？!?;；,，.\n]", before)[-1]
        if not NEGATION_PATTERN.search(before):
            return False
    return True


READ_COMMAND_MARKERS = (
    "get-content",
    "readalltext",
    "read_text",
    "type ",
    "type\t",
    "more ",
    "cat ",
    "sed ",
    "head ",
    "tail ",
    "bat ",
    "rg ",
    "ripgrep ",
    "grep ",
)


def codex_command_text(raw_command: Any) -> str:
    if isinstance(raw_command, list):
        return " ".join(str(part) for part in raw_command if part is not None)
    return str(raw_command or "")


def codex_command_reads_skill(item: dict[str, Any]) -> bool:
    command = codex_command_text(item.get("command"))
    lowered = command.lower()
    if "skill.md" not in lowered or not any(marker in lowered for marker in READ_COMMAND_MARKERS):
        return False
    status = str(item.get("status") or "").lower()
    exit_code = item.get("exit_code")
    return status in {"completed", "success"} and exit_code in {0, "0", None}


def codex_exec_read_keys(command: str, output: Any, inventory: dict[str, SkillInfo]) -> set[str]:
    """Match successful functions.exec reads to the returned skill header, not just a path."""
    text = (codex_message_text({"content": output}) or "").replace("\r", "")
    if not text.startswith("Script completed\n") or "\nOutput:\n" not in text:
        return set()
    body = text.split("\nOutput:\n", 1)[1]
    # text(result) serializes exec_command; text(result.output) returns plain text.
    parts = []
    for line in body.splitlines():
        if line.lstrip().startswith("{"):
            try:
                result = json.loads(line)
            except json.JSONDecodeError:
                pass
            else:
                if isinstance(result, dict) and "output" in result:
                    if result.get("exit_code") == 0 and isinstance(result["output"], str):
                        parts.append(result["output"].replace("\r", ""))
                    continue
        parts.append(line)
    body = "\n".join(parts)
    names = set()
    # Mixed command output may contain several skill files or unrelated text.
    sections = re.split(r"(?m)^---[ \t]*$", body)
    for header, content in zip(sections[1:], sections[2:]):
        name = re.search(r"(?m)^name:[ \t]*(.+)$", header)
        if name and content.strip() and re.search(r"(?m)^description:", header):
            names.add(name[1].strip().strip("'\"").lower())
    if not names:
        return set()
    matched = set()
    for line in command.splitlines():
        if "skill.md" in line.lower() and any(m in line.lower() for m in READ_COMMAND_MARKERS):
            matched.update(command_skill_keys(line.replace("\\\\", "\\"), inventory))
    return {key for key in matched if inventory[key].name.lower() in names}


def command_skill_keys(command: str, inventory: dict[str, SkillInfo]) -> set[str]:
    normalized_command = os.path.normcase(command).replace("\\", "/").lower()
    matched: set[str] = set()
    for key, skill in inventory.items():
        if any(alias and alias in normalized_command for alias in skill.path_aliases):
            matched.add(key)
    return matched


def path_skill_keys(file_path: str, inventory: dict[str, SkillInfo]) -> set[str]:
    normalized = os.path.normcase(file_path).replace("\\", "/").strip().lower()
    if not (normalized == "skill.md" or normalized.endswith("/skill.md")):
        return set()
    matched: set[str] = set()
    for key, skill in inventory.items():
        if any(
            alias and (normalized == alias or normalized.endswith("/" + alias))
            for alias in skill.path_aliases
        ):
            matched.add(key)
    return matched


def decode_antigravity_arg(value: Any) -> str:
    if not isinstance(value, str):
        return ""
    stripped = value.strip()
    if len(stripped) >= 2 and stripped[0] == '"' and stripped[-1] == '"':
        try:
            decoded = json.loads(stripped)
            if isinstance(decoded, str):
                return decoded
        except json.JSONDecodeError:
            pass
    return value


T3_NON_USER_PROMPT_RE = re.compile(
    r"\A\s*(?:\[T3 Code:[^\r\n]*\bnot (?:from )?the user\b[^\r\n]*\]|Delegated task )"
)
T3_SERVER_ERROR_STOP_RE = re.compile(
    r"\A\s*Note: T3 Code stopped your previous turn because of a server error, not because of the user\."
)


def is_t3_non_user_prompt(text: str) -> bool:
    cleaned = re.sub(
        r"<t3_code_instructions>.*?</t3_code_instructions>", "", text, flags=re.DOTALL
    )
    if T3_SERVER_ERROR_STOP_RE.search(cleaned):
        parts = re.split(r"(?:\r?\n){2,}User message:\r?\n", cleaned, maxsplit=1)
        if len(parts) < 2 or not parts[1].strip():
            return True
        cleaned = parts[1]
    return bool(T3_NON_USER_PROMPT_RE.search(cleaned))


def strip_t3_context_wrappers(text: str) -> str:
    text = re.sub(
        r"<t3_code_instructions>.*?</t3_code_instructions>", "", text, flags=re.DOTALL
    )
    text = re.sub(
        r"<assistant_citations\b[^>]*>.*?</assistant_citations>", "", text, flags=re.DOTALL
    )
    text = re.sub(r"<t3_context\b[^>]*>.*?</t3_context>", "", text, flags=re.DOTALL)
    if re.match(r"\s*Context handoff \([^)\r\n]+\):", text) or T3_SERVER_ERROR_STOP_RE.search(text):
        parts = re.split(r"(?:\r?\n){2,}User message:\r?\n", text, maxsplit=1)
        text = parts[1] if len(parts) == 2 else ""
    return text


def extract_antigravity_user_text(content: str) -> str:
    text = re.sub(
        r"<t3_code_instructions>.*?</t3_code_instructions>", "", content, flags=re.DOTALL
    )
    for tag in ("ADDITIONAL_METADATA", "USER_SETTINGS_CHANGE", "runtime_info", "workspace_folders"):
        text = re.sub(rf"<{tag}>.*?</{tag}>", "", text, flags=re.DOTALL)
    match = re.search(r"<user_request>(.*?)</user_request>", text, flags=re.DOTALL)
    if match:
        return strip_t3_context_wrappers(match.group(1)).strip()
    upper = re.search(r"<USER_REQUEST>(.*?)</USER_REQUEST>", text, flags=re.DOTALL)
    if upper:
        text = upper.group(1)
    return strip_t3_context_wrappers(text).strip()


def antigravity_generic_failed(tool_name: str, row: dict[str, Any]) -> bool:
    if row.get("status") != "DONE":
        return True
    content = str(row.get("content") or "")
    body_lines = [
        line for line in content.splitlines()
        if not line.startswith(("Created At:", "Completed At:"))
    ]
    body = "\n".join(body_lines).lstrip()
    if body.startswith("Encountered error in tool execution:"):
        return True
    if tool_name == "run_command" and re.search(r"Command exited with code [1-9]\d*", content):
        return True
    return False


def list_antigravity_transcripts(root: RootSpec) -> list[tuple[Path, bool]]:
    if not root.path.is_dir():
        return []
    by_dir: dict[Path, dict[str, Path]] = defaultdict(dict)
    for name in ("transcript_full.jsonl", "transcript.jsonl"):
        for path in root.path.rglob(name):
            if path.is_file():
                by_dir[path.parent][name] = path
    selected: list[tuple[Path, bool]] = []
    for parent in sorted(by_dir, key=lambda item: item.as_posix().lower()):
        entries = by_dir[parent]
        if "transcript_full.jsonl" in entries:
            selected.append((entries["transcript_full.jsonl"], False))
        elif "transcript.jsonl" in entries:
            selected.append((entries["transcript.jsonl"], True))
    return selected


def antigravity_session_id(path: Path) -> str:
    parent = path.parent
    if parent.name == "logs" and parent.parent.name == ".system_generated":
        return parent.parent.parent.name
    return parent.name or path.stem


def scan_antigravity_history(
    roots: list[RootSpec],
    inventory: dict[str, SkillInfo],
    aliases: dict[str, set[str]],
    matcher: TriggerMatcher,
    usage: dict[str, list[dict[str, Any]]],
    candidates: CandidateCollector,
    warnings: WarningCollector,
    window: AuditWindow,
    args: argparse.Namespace,
) -> tuple[int, set[tuple[str, str, str]], set[tuple[str, str, str]]]:
    excluded_sessions: set[tuple[str, str, str]] = set()
    subagent_sessions: set[tuple[str, str, str]] = set()
    seen_messages: set[tuple[str, str]] = set()
    seen_reads: set[tuple[str, str]] = set()
    scanned_files = 0
    for root in roots:
        for path, is_compact in list_antigravity_transcripts(root):
            scanned_files += 1
            session_id = antigravity_session_id(path)
            rel_path = path.relative_to(root.path).as_posix()
            if context_is_bridge(rel_path):
                excluded_sessions.add((root.root_id, rel_path, session_id))
                continue
            rows = list(iter_json_lines(path, root, warnings))
            if not rows:
                continue
            has_user_explicit = any(
                row.get("type") == "USER_INPUT" and row.get("source") == "USER_EXPLICIT"
                for _, row in rows
            )
            has_record_in_window = window.start is None
            if not has_record_in_window:
                for _, row in rows:
                    ts = str(row.get("created_at") or row.get("timestamp") or "")
                    if not ts:
                        continue
                    try:
                        if window.contains(parse_iso_datetime(ts, window.timezone)):
                            has_record_in_window = True
                            break
                    except (TypeError, ValueError):
                        continue
            if not has_user_explicit and has_record_in_window:
                subagent_sessions.add((root.root_id, rel_path, session_id))

            user_messages: list[tuple[MessageRecord, bool]] = []
            read_events: list[tuple[str, str, str, dict[str, Any], str, set[str]]] = []
            current_request_id = ""
            index = 0
            total_rows = len(rows)
            while index < total_rows:
                line_number, row = rows[index]
                row_type = str(row.get("type") or "")
                row_status = str(row.get("status") or "")
                timestamp = str(row.get("created_at") or row.get("timestamp") or "")
                source = source_ref(root, path, line_number)
                step_id = f"step-{row.get('step_index', line_number)}"

                if row_type == "SYSTEM_MESSAGE" and not current_request_id:
                    current_request_id = step_id
                    index += 1
                    continue

                if row_type == "USER_INPUT":
                    if row_status != "DONE":
                        index += 1
                        continue
                    current_request_id = step_id
                    truncated = row.get("truncated_fields")
                    if is_compact and isinstance(truncated, list) and "content" in truncated:
                        if not timestamp or timestamp_in_window(
                            timestamp, window, warnings, source, target="Antigravity user record"
                        ):
                            warnings.truncated_user_record(
                                source,
                                "Antigravity compact transcript truncated USER_INPUT.content without transcript_full.jsonl",
                            )
                        index += 1
                        continue
                    raw_content = row.get("content")
                    if not isinstance(raw_content, str) or not raw_content.strip():
                        index += 1
                        continue
                    user_text = extract_antigravity_user_text(raw_content)
                    if not user_text:
                        index += 1
                        continue
                    if not timestamp:
                        warnings.missing_field(source, "Antigravity user record is missing timestamp")
                        index += 1
                        continue
                    if not timestamp_in_window(
                        timestamp, window, warnings, source, target="Antigravity user record"
                    ):
                        index += 1
                        continue
                    is_explicit_human = (
                        row.get("source") == "USER_EXPLICIT"
                        and not is_t3_non_user_prompt(user_text)
                    )
                    user_messages.append(
                        (
                            MessageRecord(
                                host="agy",
                                session_id=session_id,
                                timestamp=timestamp,
                                text=user_text,
                                source=source,
                                message_id=step_id,
                                request_id=current_request_id,
                            ),
                            is_explicit_human,
                        )
                    )
                    index += 1
                    continue

                if row_type == "PLANNER_RESPONSE":
                    tool_calls = row.get("tool_calls")
                    generic_rows: list[tuple[int, dict[str, Any]]] = []
                    cursor = index + 1
                    while cursor < total_rows and rows[cursor][1].get("type") == "GENERIC":
                        generic_rows.append(rows[cursor])
                        cursor += 1
                    if row_status == "DONE" and isinstance(tool_calls, list) and tool_calls:
                        for call_idx, tool_call in enumerate(tool_calls):
                            if call_idx >= len(generic_rows) or not isinstance(tool_call, dict):
                                continue
                            gen_line, gen_row = generic_rows[call_idx]
                            tool_name = str(tool_call.get("name") or "")
                            tool_args = tool_call.get("args")
                            if not isinstance(tool_args, dict):
                                continue
                            if antigravity_generic_failed(tool_name, gen_row):
                                continue
                            matched_keys: set[str] = set()
                            detail_text = ""
                            if tool_name in {"read_file", "view_file"}:
                                raw_path = (
                                    tool_args.get("Path")
                                    or tool_args.get("AbsolutePath")
                                    or tool_args.get("path")
                                )
                                decoded_path = decode_antigravity_arg(raw_path)
                                if decoded_path:
                                    matched_keys = path_skill_keys(decoded_path, inventory)
                                    detail_text = decoded_path
                            elif tool_name == "run_command":
                                raw_cmd = tool_args.get("CommandLine") or tool_args.get("command")
                                decoded_cmd = decode_antigravity_arg(raw_cmd)
                                lowered_cmd = decoded_cmd.lower()
                                if "skill.md" in lowered_cmd and any(
                                    marker in lowered_cmd for marker in READ_COMMAND_MARKERS
                                ):
                                    matched_keys = command_skill_keys(decoded_cmd, inventory)
                                    detail_text = decoded_cmd
                            if not matched_keys:
                                continue
                            gen_source = source_ref(root, path, gen_line)
                            event_ts = str(
                                gen_row.get("created_at")
                                or gen_row.get("timestamp")
                                or timestamp
                                or ""
                            )
                            if not event_ts:
                                warnings.missing_field(
                                    gen_source, "Antigravity skill read is missing timestamp"
                                )
                                continue
                            if not timestamp_in_window(
                                event_ts, window, warnings, gen_source, target="Antigravity skill read"
                            ):
                                continue
                            if not current_request_id:
                                warnings.unmapped_request(
                                    gen_source,
                                    "Antigravity skill read could not be mapped to a user request",
                                )
                                continue
                            read_id = f"{step_id}:call-{call_idx}"
                            read_events.append(
                                (
                                    current_request_id,
                                    event_ts,
                                    detail_text,
                                    gen_source,
                                    read_id,
                                    matched_keys,
                                )
                            )
                    index = cursor
                    continue

                index += 1

            observed_by_request: dict[str, set[str]] = defaultdict(set)
            for req_id, _ts, _detail, _src, _read_id, matched_keys in read_events:
                observed_by_request[req_id].update(matched_keys)

            for message, is_explicit_human in user_messages:
                msg_key = (session_id, message.request_id)
                if msg_key in seen_messages:
                    continue
                seen_messages.add(msg_key)
                message.used_skills.update(observed_by_request.get(message.request_id, set()))
                explicit = extract_explicit_skills(message.text, aliases) if is_explicit_human else set()
                for skill_key in sorted(explicit):
                    usage[skill_key].append(
                        build_usage_event(
                            host="agy",
                            kind="explicit_user_invocation",
                            skill=inventory[skill_key],
                            message=message,
                            detail_text=message.text,
                            args=args,
                        )
                    )
                if has_user_explicit and is_explicit_human:
                    add_candidates(message, inventory, matcher, explicit, candidates, args)

            for req_id, event_ts, detail_text, gen_source, read_id, matched_keys in read_events:
                if (session_id, read_id) in seen_reads:
                    continue
                seen_reads.add((session_id, read_id))
                message = MessageRecord(
                    host="agy",
                    session_id=session_id,
                    timestamp=event_ts,
                    text=detail_text,
                    source=gen_source,
                    message_id=read_id,
                    request_id=req_id,
                )
                for skill_key in sorted(matched_keys):
                    usage[skill_key].append(
                        build_usage_event(
                            host="agy",
                            kind="observed_skill_read",
                            skill=inventory[skill_key],
                            message=message,
                            detail_text=detail_text,
                            args=args,
                        )
                    )
    return scanned_files, excluded_sessions, subagent_sessions


def read_frontmatter_for_budget(path: Path) -> tuple[str, str, bool]:
    text = path.read_text(encoding="utf-8", errors="replace").lstrip("\ufeff")
    match = FRONTMATTER_PATTERN.match(text)
    if not match:
        return path.parent.name, "", False
    name = ""
    description_lines: list[str] = []
    collecting_description = False
    disabled = False
    for line in match.group(1).splitlines():
        if re.match(r"^disable-model-invocation\s*:\s*true\b", line.strip(), re.IGNORECASE):
            disabled = True
            collecting_description = False
            continue
        if re.match(r"^name\s*:", line):
            name = line.split(":", 1)[1].strip().strip("'\"")
            collecting_description = False
            continue
        if re.match(r"^description\s*:", line):
            value = line.split(":", 1)[1].strip()
            collecting_description = value in {"", "|", ">", "|-", ">-"}
            if not collecting_description:
                description_lines.append(value.strip("'\""))
            continue
        if collecting_description and (line.startswith(" ") or line.startswith("\t")):
            description_lines.append(line.strip())
        elif line and not line.startswith((" ", "\t")):
            collecting_description = False
    return name or path.parent.name, " ".join(description_lines).strip(), disabled


def load_agy_skills_excludes(config_paths: Sequence[Path]) -> set[str]:
    excluded: set[str] = set()
    seen: set[Path] = set()
    for raw_path in config_paths:
        try:
            resolved = raw_path.resolve()
        except OSError:
            resolved = raw_path
        if resolved in seen or not raw_path.is_file():
            continue
        seen.add(resolved)
        try:
            payload = json.loads(raw_path.read_text(encoding="utf-8-sig"))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError):
            continue
        if not isinstance(payload, dict):
            continue
        raw_exclude = payload.get("exclude")
        if isinstance(raw_exclude, list):
            for item in raw_exclude:
                if isinstance(item, str) and item.strip():
                    excluded.add(item.strip())
    return excluded


def resolve_mounted_agy_builtin_names(profile_config_dir: Path | None) -> set[str]:
    mounted = set(AGY_ACP_BASE_BUILTIN_SKILLS)
    if profile_config_dir is None or not profile_config_dir.is_dir():
        return mounted
    cfg_file = profile_config_dir / "config.json"
    if not cfg_file.is_file():
        return mounted
    try:
        payload = json.loads(cfg_file.read_text(encoding="utf-8-sig"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return mounted
    if isinstance(payload, dict):
        plugins = payload.get("plugins")
        if isinstance(plugins, dict):
            swarm = plugins.get("swarm")
            if isinstance(swarm, dict) and swarm.get("enabled") is True:
                mounted.update(AGY_ACP_SWARM_BUILTIN_SKILLS)
    return mounted


def estimate_agy_context_budget(
    config_skills_root: Path | None,
    display_skills_root: Path | None = None,
    builtin_skills_root: Path | None = None,
    budget_bytes: int = AGY_BUDGET_DEFAULT_BYTES,
    skills_config_paths: Sequence[Path] | None = None,
) -> dict[str, Any] | None:
    """Empirical estimator for T3 Antigravity <skills> water-fill budget truncation.

    Honors top-level `exclude` in `<config>/skills.json` (agy ignores Claude's
    `disable-model-invocation`), filters embedded builtin directories to the
    ACP-mounted builtin set, sorts formatted entries shortest-first by UTF-8
    byte length, and accumulates up to `budget_bytes`.
    Returns a path-free, sanitized summary clearly marked as an estimate.
    """
    if config_skills_root is None or not config_skills_root.is_dir():
        return None
    display_root = display_skills_root or config_skills_root
    candidate_configs = (
        list(skills_config_paths)
        if skills_config_paths is not None
        else [config_skills_root.parent / "skills.json", display_root.parent / "skills.json"]
    )
    excluded_by_config = load_agy_skills_excludes(candidate_configs)
    mounted_builtins = resolve_mounted_agy_builtin_names(display_root.parent)

    entries: list[tuple[int, str, str]] = []
    config_excluded_count = 0
    for skill_md in sorted(config_skills_root.glob("*/SKILL.md"), key=lambda item: item.parent.name.lower()):
        dir_name = skill_md.parent.name
        name, description, _disabled = read_frontmatter_for_budget(skill_md)
        if dir_name in excluded_by_config or name in excluded_by_config:
            config_excluded_count += 1
            continue
        shown_path = display_root / dir_name / "SKILL.md"
        formatted = f"- {name} ({shown_path}): {description}\n"
        entries.append((len(formatted.encode("utf-8")), name, "user"))
    if builtin_skills_root is not None and builtin_skills_root.is_dir():
        is_acp_builtin_tree = (
            builtin_skills_root.name.lower() == "skills"
            and builtin_skills_root.parent.name.lower() == "builtin"
        )
        for skill_md in sorted(
            builtin_skills_root.glob("*/SKILL.md"), key=lambda item: item.parent.name.lower()
        ):
            name, description, _disabled = read_frontmatter_for_budget(skill_md)
            if is_acp_builtin_tree and name not in mounted_builtins:
                continue
            formatted = f"- {name} ({skill_md}): {description}\n"
            entries.append((len(formatted.encode("utf-8")), name, "builtin"))
    entries.sort(key=lambda item: (item[0], item[1].lower()))
    included_bytes = 0
    included: list[str] = []
    excluded: list[str] = []
    for size, name, _kind in entries:
        if included_bytes + size <= budget_bytes:
            included_bytes += size
            included.append(name)
        else:
            excluded.append(name)
    return {
        "basis": AGY_BUDGET_BASIS,
        "is_estimate": True,
        "budget_bytes": budget_bytes,
        "config_excluded_count": config_excluded_count,
        "total_skills": len(entries),
        "user_skills": sum(1 for _size, _name, kind in entries if kind == "user"),
        "builtin_skills": sum(1 for _size, _name, kind in entries if kind == "builtin"),
        "total_bytes": sum(size for size, _name, _kind in entries),
        "included_count": len(included),
        "included_bytes": included_bytes,
        "estimated_excluded_count": len(excluded),
        "estimated_excluded_skills": sorted(excluded, key=str.lower),
    }


def detect_default_agy_budget_roots(user: Path) -> tuple[Path | None, Path | None, Path | None]:
    config_root = user / ".gemini" / "config" / "skills"
    if not config_root.is_dir():
        return None, None, None
    t3_root = user / ".t3" / "userdata" / "providers" / "antigravity"
    display_root: Path | None = config_root
    builtin_root: Path | None = None
    if t3_root.is_dir():
        for child in sorted(t3_root.iterdir(), key=lambda item: item.name.lower()):
            if not child.is_dir():
                continue
            candidate_cfg = child / "config" / "skills"
            if candidate_cfg.is_dir():
                display_root = candidate_cfg
                candidate_builtin = child / "antigravity-acp" / "builtin" / "skills"
                if candidate_builtin.is_dir():
                    builtin_root = candidate_builtin
                break
    return config_root, display_root, builtin_root


def deduplicate_usage_events(
    usage: dict[str, list[dict[str, Any]]]
) -> dict[str, list[dict[str, Any]]]:
    result: dict[str, list[dict[str, Any]]] = {}
    for skill_key, events in usage.items():
        grouped: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
        for event in events:
            grouped[(event["host"], event["request_ref"])].append(event)
        collapsed: list[dict[str, Any]] = []
        for group in grouped.values():
            ordered = sorted(
                group,
                key=lambda item: (
                    item["timestamp"],
                    item["source"]["path"],
                    item["source"]["line"],
                ),
            )
            primary = dict(ordered[0])
            evidence_kinds = sorted({item["kind"] for item in group})
            primary["kind"] = evidence_kinds[0] if len(evidence_kinds) == 1 else "multiple"
            primary["evidence_kinds"] = evidence_kinds
            collapsed.append(primary)
        result[skill_key] = sorted(
            collapsed,
            key=lambda item: (item["timestamp"], item["host"], item["source"]["path"]),
        )
    return result


def scan_codex_history(
    roots: list[RootSpec],
    inventory: dict[str, SkillInfo],
    aliases: dict[str, set[str]],
    matcher: TriggerMatcher,
    usage: dict[str, list[dict[str, Any]]],
    candidates: CandidateCollector,
    warnings: WarningCollector,
    window: AuditWindow,
    args: argparse.Namespace,
) -> tuple[int, set[tuple[str, str, str]], set[tuple[str, str, str]], set[tuple[str, str, str]]]:
    excluded_sessions: set[tuple[str, str, str]] = set()
    approval_review_sessions: set[tuple[str, str, str]] = set()
    subagent_sessions: set[tuple[str, str, str]] = set()
    seen_messages: set[tuple[str, str]] = set()
    seen_commands: set[tuple[str, str]] = set()
    scanned_files = 0
    for root in roots:
        for path in list_history_files(root, (".jsonl",)):
            scanned_files += 1
            session_id, session_bridge, session_approval_review, session_subagent = read_codex_session_metadata(path)
            if session_approval_review:
                approval_review_sessions.add(
                    (root.root_id, path.relative_to(root.path).as_posix(), session_id)
                )
                continue
            if session_bridge:
                excluded_sessions.add((root.root_id, path.relative_to(root.path).as_posix(), session_id))
                continue
            if session_subagent:
                subagent_sessions.add((root.root_id, path.relative_to(root.path).as_posix(), session_id))

            preferred: dict[tuple[str, str], MessageRecord] = {}
            priorities: dict[tuple[str, str], int] = {}
            command_events: list[tuple[str, str, str, dict[str, Any], dict[str, Any], set[str]]] = []
            current_turn_id = ""
            exec_calls: dict[str, tuple[str, str]] = {}
            for line_number, row in iter_json_lines(path, root, warnings):
                row_type = row.get("type")
                payload = row.get("payload")
                if not isinstance(payload, dict):
                    continue
                timestamp = str(row.get("timestamp") or payload.get("timestamp") or "")
                source = source_ref(root, path, line_number)
                payload_turn_id = str(payload.get("turn_id") or "")
                if payload_turn_id:
                    current_turn_id = payload_turn_id

                if row_type == "response_item" and payload.get("call_id"):
                    call_id = str(payload["call_id"])
                    if (payload.get("type") == "custom_tool_call"
                            and payload.get("name") in {"exec", "functions.exec"}
                            and payload.get("status") in {None, "completed", "success"}):
                        command = str(payload.get("input") or "")
                        if current_turn_id and "skill.md" in command.lower():
                            exec_calls[call_id] = (current_turn_id, command)
                    elif payload.get("type") == "custom_tool_call_output" and call_id in exec_calls:
                        request_id, command = exec_calls.pop(call_id)
                        if request_id != current_turn_id:
                            continue
                        keys = codex_exec_read_keys(command, payload.get("output"), inventory)
                        if keys and timestamp_in_window(
                            timestamp, window, warnings, source, target="Codex skill read"
                        ):
                            command_events.append(
                                (request_id, timestamp, command, source, {"id": call_id}, keys)
                            )
                        continue

                item = payload.get("item")
                if (
                    row_type == "event_msg"
                    and payload.get("type") == "item_completed"
                    and isinstance(item, dict)
                    and item.get("type") == "CommandExecution"
                    and codex_command_reads_skill(item)
                ):
                    cmd_text = codex_command_text(item.get("command"))
                    matched_keys = command_skill_keys(cmd_text, inventory)
                    if not matched_keys:
                        continue
                    request_id = payload_turn_id or current_turn_id
                    if not request_id:
                        warnings.unmapped_request(
                            source,
                            "Codex skill read could not be mapped to a user request",
                        )
                        continue
                    if not timestamp:
                        warnings.missing_field(source, "Codex skill read is missing timestamp")
                        continue
                    if not timestamp_in_window(
                        timestamp, window, warnings, source, target="Codex skill read"
                    ):
                        continue
                    command_events.append(
                        (request_id, timestamp, cmd_text, source, item, matched_keys)
                    )
                    continue

                priority = 0
                text_value: str | None = None
                request_id = payload_turn_id or current_turn_id
                message_payload = payload
                if (
                    row_type == "event_msg"
                    and payload.get("type") == "item_completed"
                    and isinstance(item, dict)
                    and item.get("type") == "UserMessage"
                ):
                    priority = 3
                    request_id = payload_turn_id or str(item.get("id") or "")
                    message_payload = item
                    text_value = codex_message_text(item)
                elif row_type == "event_msg" and payload.get("type") == "user_message":
                    priority = 2
                    text_value = codex_message_text(payload)
                elif (
                    row_type == "response_item"
                    and payload.get("type") == "message"
                    and payload.get("role") == "user"
                ):
                    priority = 1
                    text_value = codex_message_text(payload)
                else:
                    continue
                if text_value is None or not text_value.strip():
                    if codex_message_has_non_text_content(message_payload):
                        warnings.non_text_user_record(
                            source,
                            "Codex user record contains only image or attachment content",
                        )
                        continue
                    warnings.missing_field(source, "Codex user record is missing message text")
                    continue
                if not timestamp:
                    warnings.missing_field(source, "Codex user record is missing timestamp")
                    continue
                if not timestamp_in_window(
                    timestamp, window, warnings, source, target="Codex user record"
                ):
                    continue
                request_id = request_id or f"legacy:{timestamp}"
                key = (session_id, request_id)
                if priority <= priorities.get(key, -1):
                    continue
                preferred[key] = MessageRecord(
                    host="codex",
                    session_id=session_id,
                    timestamp=timestamp,
                    text=text_value,
                    source=source,
                    message_id=request_id,
                    request_id=request_id,
                )
                priorities[key] = priority

            observed_by_request: dict[str, set[str]] = defaultdict(set)
            for request_id, _timestamp, _command, _source, _item, matched_keys in command_events:
                observed_by_request[request_id].update(matched_keys)

            for key in sorted(preferred, key=lambda item: item[1]):
                if key in seen_messages:
                    continue
                seen_messages.add(key)
                message = preferred[key]
                # A successful Skill.md read can occur after the user record
                # in the same turn. Apply that evidence before testing for a
                # missed-use candidate, not only when counting usage events.
                message.used_skills.update(observed_by_request.get(message.request_id, set()))
                explicit = extract_explicit_skills(message.text, aliases)
                for skill_key in sorted(explicit):
                    usage[skill_key].append(
                        build_usage_event(
                            host="codex",
                            kind="explicit_user_invocation",
                            skill=inventory[skill_key],
                            message=message,
                            detail_text=message.text,
                            args=args,
                        )
                    )
                # A child agent's task prompt is orchestrator-authored, not a
                # human request to infer missing skills from. Keep counting
                # explicit calls and actual reads above; omit only its
                # generated prompt from missed-use candidate screening.
                if not session_subagent and not is_t3_non_user_prompt(message.text):
                    add_candidates(message, inventory, matcher, explicit, candidates, args)

            for request_id, timestamp, command, source, item, matched_keys in command_events:
                command_id = str(item.get("id") or f"{source['path']}:{source['line']}")
                if (session_id, command_id) in seen_commands:
                    continue
                seen_commands.add((session_id, command_id))
                message = MessageRecord(
                    host="codex",
                    session_id=session_id,
                    timestamp=timestamp,
                    text=command,
                    source=source,
                    message_id=command_id,
                    request_id=request_id,
                )
                for skill_key in sorted(matched_keys):
                    usage[skill_key].append(
                        build_usage_event(
                            host="codex",
                            kind="observed_skill_read",
                            skill=inventory[skill_key],
                            message=message,
                            detail_text=command,
                            args=args,
                        )
                    )
    return scanned_files, excluded_sessions, approval_review_sessions, subagent_sessions


def claude_user_record_is_internal(row: dict[str, Any], text: str) -> bool:
    """Return True for host-injected companion records, not user requests."""
    if row.get("isMeta") is True or claude_ide_context_only(text):
        return True
    if row.get("turnCompanion") is True:
        return True
    if row.get("sourceToolUseID"):
        return True
    if str(row.get("type") or "") == "attachment":
        return True
    normalized = text.lstrip()
    return normalized.startswith("Base directory for this skill:")


def claude_host_generated_prompt(row: dict[str, Any], text: str = "") -> bool:
    origin = row.get("origin")
    return (
        row.get("isCompactSummary") is True
        or (isinstance(origin, dict) and origin.get("kind") == "task-notification")
        or (row.get("isSidechain") is True and bool(row.get("agentId")))
        or is_t3_non_user_prompt(text)
    )


def claude_text_content(message: Any) -> str:
    if not isinstance(message, dict):
        return ""
    content = message.get("content")
    if isinstance(content, str):
        return content
    if not isinstance(content, list):
        return ""
    parts = [
        item.get("text", "")
        for item in content
        if isinstance(item, dict) and item.get("type") == "text" and isinstance(item.get("text"), str)
    ]
    return "\n".join(part for part in parts if part)


def claude_ide_context_only(text: str) -> bool:
    return bool(re.fullmatch(r"\s*(?:<ide_opened_file>(?:(?!</?ide_opened_file>).)*</ide_opened_file>\s*)+", text, re.DOTALL))


def ancestor_user_id(
    parent_id: str,
    nodes: dict[str, tuple[str, str]],
    eligible_users: set[str],
    request_boundaries: set[str],
) -> str:
    current = parent_id
    visited: set[str] = set()
    while current and current not in visited:
        if current in request_boundaries:
            return ""
        visited.add(current)
        node = nodes.get(current)
        if node is None:
            return ""
        node_type, parent = node
        # Claude records tool results as `type=user` too. They are transport
        # records, not new user requests, so continue to the nearest user node
        # that actually contains user-authored text.
        if node_type == "user" and current in eligible_users:
            return current
        current = parent
    return ""


def scan_claude_history(
    roots: list[RootSpec],
    inventory: dict[str, SkillInfo],
    aliases: dict[str, set[str]],
    matcher: TriggerMatcher,
    usage: dict[str, list[dict[str, Any]]],
    candidates: CandidateCollector,
    warnings: WarningCollector,
    window: AuditWindow,
    args: argparse.Namespace,
) -> tuple[int, set[tuple[str, str, str]]]:
    excluded_sessions: set[tuple[str, str, str]] = set()
    seen_user_ids: set[tuple[str, str]] = set()
    seen_tool_ids: set[tuple[str, str]] = set()
    scanned_files = 0
    for root in roots:
        for path in list_history_files(root, (".jsonl",)):
            scanned_files += 1
            nodes: dict[str, tuple[str, str]] = {}
            users: dict[str, MessageRecord] = {}
            candidate_users_in_window: set[str] = set()
            tools_found: list[tuple[str, str, str, str, dict[str, Any], str, str]] = []
            expanded_commands: list[tuple[str, str, str, str, str, str]] = []
            command_prompts: dict[str, tuple[str, str, str]] = {}
            host_context: dict[str, tuple[str, str]] = {}
            request_boundaries: set[str] = set()
            bridge_session_ids: set[str] = set()
            file_session_ids: set[str] = set()
            for line_number, row in iter_json_lines(path, root, warnings):
                row_type = str(row.get("type") or "")
                row_id = str(row.get("uuid") or "")
                parent_id = str(row.get("parentUuid") or "")
                session_id = str(row.get("sessionId") or row.get("session_id") or path.stem)
                timestamp = str(row.get("timestamp") or f"line-{line_number}")
                source = source_ref(root, path, line_number)
                file_session_ids.add(session_id)
                if context_is_bridge(row.get("cwd")) or context_is_bridge(row.get("projectPath")):
                    bridge_session_ids.add(session_id)
                if row_id:
                    nodes[row_id] = (row_type, parent_id)

                prompt_id = str(row.get("promptId") or "")
                recorded_session_id = str(row.get("sessionId") or row.get("session_id") or "")
                if row_type == "attachment" and row_id:
                    attachment = row.get("attachment")
                    queued_user_prompt = (
                        isinstance(attachment, dict)
                        and attachment.get("type") == "queued_command"
                        and attachment.get("commandMode") == "prompt"
                    )
                    if queued_user_prompt:
                        queued_text = claude_text_content({"content": attachment.get("prompt")})
                        queued_ts = str(attachment.get("timestamp") or timestamp)
                        if queued_text.strip():
                            nodes[row_id] = ("user", parent_id)
                            users[row_id] = MessageRecord(
                                host="claude",
                                session_id=session_id,
                                timestamp=queued_ts,
                                text=queued_text,
                                source=source,
                                message_id=row_id,
                                request_id=row_id,
                            )
                            if (
                                not claude_host_generated_prompt(row, queued_text)
                                and not claude_host_generated_prompt(attachment, queued_text)
                                and timestamp_in_window(
                                    queued_ts, window, warnings, source, target="Claude queued user record"
                                )
                            ):
                                candidate_users_in_window.add(row_id)
                        else:
                            request_boundaries.add(row_id)
                    else:
                        host_context[row_id] = (recorded_session_id, prompt_id)

                if row_type == "user":
                    text_value = claude_text_content(row.get("message"))
                    if row_id and (
                        row.get("isMeta") is True
                        or claude_ide_context_only(text_value)
                    ):
                        host_context[row_id] = (recorded_session_id, prompt_id)
                    command_match = re.fullmatch(
                        r"\s*<command-message>([\w.-]+)</command-message>\s*<command-name>/([\w.-]+)</command-name>"
                        r"\s*(?:<command-args>.*?</command-args>\s*)?",
                        text_value,
                        re.DOTALL,
                    )
                    if command_match and row_id and prompt_id and command_match.group(1) == command_match.group(2):
                        command_prompts[row_id] = (session_id, prompt_id, command_match.group(1))
                    parts = row.get("message", {}).get("content") if isinstance(row.get("message"), dict) else None
                    text_parts = [part.get("text", "") for part in parts if isinstance(part, dict) and part.get("type") == "text"] if isinstance(parts, list) else []
                    base_parts = [part for part in text_parts if isinstance(part, str) and part.startswith("Base directory for this skill:")]
                    command_id = parent_id
                    if base_parts and prompt_id:
                        # Only host context in this session and prompt may separate
                        # a slash command from its expansion.
                        visited = {row_id}
                        while command_id and command_id not in visited and command_id not in command_prompts:
                            visited.add(command_id)
                            if command_id not in host_context:
                                break
                            context_session, context_prompt = host_context[command_id]
                            if (context_session and context_session != session_id) or (
                                context_prompt and context_prompt != prompt_id
                            ):
                                break
                            command_id = nodes[command_id][1]
                    preceding_command = command_prompts.get(command_id)
                    if base_parts and preceding_command and preceding_command[:2] == (session_id, prompt_id):
                        base_match = re.match(r"Base directory for this skill:\s*([^\r\n]+)", base_parts[0])
                        if base_match:
                            base_name = base_match.group(1).strip().rstrip("/\\").replace("\\", "/").rsplit("/", 1)[-1]
                            if normalize_name(base_name) == normalize_name(preceding_command[2]):
                                expanded_commands.append((command_id, session_id, prompt_id, base_name, timestamp, source))
                                # Preserve any real text that accompanies the injected skill body.
                                remaining = [part for part in text_parts if part not in base_parts and part.strip()
                                             and not claude_ide_context_only(part)]
                                if not remaining:
                                    continue
                                text_value = "\n".join(remaining)
                    if text_value.strip() and not claude_user_record_is_internal(row, text_value):
                        user_key = row_id or f"line-{line_number}"
                        users[user_key] = MessageRecord(
                            host="claude",
                            session_id=session_id,
                            timestamp=timestamp,
                            text=text_value,
                            source=source,
                            message_id=user_key,
                            request_id=user_key,
                        )
                        # Keep the transcript node for attributing real Skill calls. Only
                        # user-authored prompts can provide evidence of a missed call.
                        if not claude_host_generated_prompt(row, text_value) and timestamp_in_window(
                            timestamp, window, warnings, source, target="Claude user record"
                        ):
                            candidate_users_in_window.add(user_key)
                    continue

                if row_type != "assistant" or not isinstance(row.get("message"), dict):
                    continue
                content = row["message"].get("content")
                if not isinstance(content, list):
                    continue
                for index, item in enumerate(content):
                    if not isinstance(item, dict) or item.get("type") != "tool_use" or item.get("name") != "Skill":
                        continue
                    tool_id = str(item.get("id") or f"{row_id}:{index}:{line_number}")
                    input_value = item.get("input")
                    raw_skill = input_value.get("skill") if isinstance(input_value, dict) else None
                    if not isinstance(raw_skill, str) or not raw_skill.strip():
                        warnings.missing_field(source, "Claude Skill tool_use is missing input.skill")
                        continue
                    args_text = input_value.get("args", "") if isinstance(input_value, dict) else ""
                    tools_found.append(
                        (
                            tool_id,
                            parent_id,
                            session_id,
                            timestamp,
                            source,
                            str(args_text or raw_skill),
                            raw_skill,
                        )
                    )

            for session_id in bridge_session_ids:
                excluded_sessions.add((root.root_id, path.relative_to(root.path).as_posix(), session_id))
            if file_session_ids and file_session_ids.issubset(bridge_session_ids):
                continue

            eligible_user_ids = set(users)
            for parent_id, session_id, prompt_id, base_name, timestamp, source in expanded_commands:
                command = command_prompts.get(parent_id)
                if not command or command[:2] != (session_id, prompt_id) or normalize_name(command[2]) != normalize_name(base_name):
                    continue
                if session_id in bridge_session_ids or parent_id not in users or not timestamp_in_window(
                    timestamp, window, warnings, source, target="Claude expanded skill"
                ):
                    continue
                matched_keys = aliases.get(normalize_name(command[2]), set())
                users[parent_id].used_skills.update(matched_keys)
                for skill_key in sorted(matched_keys):
                    message = MessageRecord(host="claude", session_id=session_id, timestamp=timestamp,
                                            text=command[2], source=source, message_id=parent_id, request_id=parent_id)
                    usage[skill_key].append(build_usage_event(host="claude", kind="expanded_slash_command",
                                              skill=inventory[skill_key], message=message,
                                              detail_text=command[2], args=args))
            for tool_id, parent_id, session_id, timestamp, source, args_text, raw_skill in tools_found:
                if session_id in bridge_session_ids or (session_id, tool_id) in seen_tool_ids:
                    continue
                seen_tool_ids.add((session_id, tool_id))
                matched_keys = aliases.get(normalize_name(raw_skill), set())
                if not matched_keys:
                    continue
                if not timestamp_in_window(
                    timestamp, window, warnings, source, target="Claude Skill tool_use"
                ):
                    continue
                user_id = ancestor_user_id(parent_id, nodes, eligible_user_ids, request_boundaries)
                if not user_id or user_id not in users:
                    warnings.unmapped_request(
                        source,
                        "Claude Skill tool_use could not be mapped to a user request",
                    )
                    continue
                users[user_id].used_skills.update(matched_keys)
                for skill_key in sorted(matched_keys):
                    message = MessageRecord(
                        host="claude",
                        session_id=session_id,
                        timestamp=timestamp,
                        text=args_text,
                        source=source,
                        message_id=tool_id,
                        request_id=user_id,
                    )
                    usage[skill_key].append(
                        build_usage_event(
                            host="claude",
                            kind="skill_tool_use",
                            skill=inventory[skill_key],
                            message=message,
                            detail_text=args_text,
                            args=args,
                        )
                    )

            for user_id, message in sorted(users.items(), key=lambda item: item[1].timestamp):
                if (
                    user_id not in candidate_users_in_window
                    or message.session_id in bridge_session_ids
                    or (message.session_id, user_id) in seen_user_ids
                ):
                    continue
                seen_user_ids.add((message.session_id, user_id))
                explicit = extract_explicit_skills(message.text, aliases)
                add_candidates(message, inventory, matcher, explicit, candidates, args)
    return scanned_files, excluded_sessions


def scan_claude_telemetry(
    roots: list[RootSpec],
    aliases: dict[str, set[str]],
    warnings: WarningCollector,
    window: AuditWindow,
) -> tuple[int, Counter[str], int]:
    scanned_files = 0
    loaded: Counter[str] = Counter()
    unmatched = 0
    for root in roots:
        for path in list_history_files(root, (".json", ".jsonl")):
            scanned_files += 1
            for line_number, row in iter_json_lines(path, root, warnings):
                event_data = row.get("event_data")
                if isinstance(event_data, str):
                    try:
                        event_data = json.loads(event_data)
                    except json.JSONDecodeError:
                        event_data = None
                if not isinstance(event_data, dict) or event_data.get("event_name") != "tengu_skill_loaded":
                    continue
                source = source_ref(root, path, line_number)
                timestamp = str(row.get("timestamp") or event_data.get("timestamp") or "")
                if window.start is not None:
                    if not timestamp:
                        continue
                    if not timestamp_in_window(
                        timestamp, window, warnings, source, target="Claude telemetry record"
                    ):
                        continue
                raw_skill = event_data.get("skill_name")
                if not isinstance(raw_skill, str) or not raw_skill.strip():
                    warnings.missing_field(source, "tengu_skill_loaded is missing event_data.skill_name")
                    continue
                matched = aliases.get(normalize_name(raw_skill), set())
                if not matched:
                    unmatched += 1
                for skill_key in matched:
                    loaded[skill_key] += 1
    return scanned_files, loaded, unmatched


def paths_from_hygiene_item(item: dict[str, Any]) -> list[str]:
    values: list[str] = []
    for key in ("path", "left", "right"):
        value = item.get(key)
        if isinstance(value, str) and value:
            values.append(value)
    return values


def possible_redundancy(
    hygiene_path: Path | None,
    inventory: dict[str, SkillInfo],
    usage: dict[str, list[dict[str, Any]]],
) -> tuple[list[dict[str, Any]], str | None]:
    if hygiene_path is None:
        return [], None
    try:
        payload = json.loads(hygiene_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        return [], f"hygiene summary could not be read: {exc.__class__.__name__}"
    findings = payload.get("findings", {})
    if not isinstance(findings, dict):
        return [], "hygiene summary has no findings object"
    candidates: dict[str, dict[str, Any]] = {}
    for category in ("duplicate_candidates", "overlap_candidates"):
        items = findings.get(category, [])
        if not isinstance(items, list):
            continue
        for item in items:
            if not isinstance(item, dict):
                continue
            related = [normalize_name(Path(path).name) for path in paths_from_hygiene_item(item)]
            related = [key for key in related if key in inventory]
            for key in related:
                if usage.get(key):
                    continue
                entry = candidates.setdefault(
                    key,
                    {
                        "skill": inventory[key].name,
                        "reason": "历史内未见使用，并与已有重复/职责重叠发现相交；仅作为人工复核候选。",
                        "hygiene_categories": [],
                        "related_skills": [],
                    },
                )
                if category not in entry["hygiene_categories"]:
                    entry["hygiene_categories"].append(category)
                for other in related:
                    if other != key and inventory[other].name not in entry["related_skills"]:
                        entry["related_skills"].append(inventory[other].name)
    result = sorted(candidates.values(), key=lambda item: item["skill"].lower())
    return result, None


def render_markdown(summary: dict[str, Any]) -> str:
    window = summary.get("window", {})
    window_label = (
        f"{window.get('start')} 至 {window.get('end')}（{window.get('timezone')}）"
        if window.get("start") and window.get("end")
        else "全部可访问历史"
    )
    lines = [
        f"# 技能触发审计（{summary['date']}）",
        "",
        "## 扫描范围",
        f"- 统计窗口：{window_label}",
        "- 计数单位：同一技能在同一用户请求内最多计 1 次。",
        f"- 技能：{summary['counts']['skills']} 个",
        f"- Codex 历史文件：{summary['counts']['codex_history_files']} 个",
        f"- Claude 历史文件：{summary['counts']['claude_history_files']} 个",
        f"- Antigravity 历史文件：{summary['counts'].get('agy_history_files', 0)} 个",
        f"- Claude telemetry 文件：{summary['counts']['claude_telemetry_files']} 个",
        "- 报告只保存配置根下的相对路径和行号；片段经过脱敏。",
        "",
        "## 已用",
    ]
    used = summary["classifications"]["已用"]
    lines.extend(
        [
            f"- `{item['skill']}`：Codex 请求 {item.get('codex_requests', 0)} 次"
            f"（显式点名 {item.get('codex_explicit', 0)}、观察到读取 {item.get('codex_observed_reads', 0)}），"
            f"Claude 请求 {item.get('claude_requests', item.get('claude_skill_calls', 0))} 次，"
            f"Antigravity 请求 {item.get('agy_requests', 0)} 次"
            f"（显式点名 {item.get('agy_explicit', 0)}、观察到读取 {item.get('agy_observed_reads', 0)}）"
            for item in used
        ]
        or ["- 无"]
    )
    lines.extend(["", "## 本期未观察到触发"])
    unseen = summary["classifications"]["历史内未见使用"]
    lines.extend([f"- `{item['skill']}`" for item in unseen] or ["- 无"])
    lines.extend(["", "## 疑似漏用"])
    missed = summary["classifications"]["疑似漏用"]
    if missed:
        for item in missed:
            detail = f"；片段：{item['excerpt']}" if "excerpt" in item else ""
            lines.append(
                f"- `{item['skill']}`（{item['host']}，{item['source']['root_id']}:{item['source']['path']}:{item['source']['line']}，命中 {', '.join(item['matched_terms'])}）{detail}"
            )
    else:
        lines.append("- 无")
    lines.extend(["", "## 可能冗余"])
    redundant = summary["classifications"]["可能冗余"]
    lines.extend(
        [
            f"- `{item['skill']}`：{item['reason']}"
            + (f" 相关技能：{', '.join(item['related_skills'])}" if item["related_skills"] else "")
            for item in redundant
        ]
        or ["- 无"]
    )
    warnings = summary["warnings"]
    lines.extend(
        [
            "",
            "## 解释边界",
            "- Codex 统计显式点名和可关联到请求的成功技能文件读取；其他隐式调用仍可能无法观察。",
            "- 未见记录不等于实际未使用，连续四个完整统计周才进入人工复核。",
            "- `tengu_skill_loaded` 只表示 Claude 启动时把技能列为候选，不计为实际使用。",
            f"- 疑似漏用候选共 {warnings['candidate_total']} 条，报告保留 {warnings['candidate_returned']} 条，截断 {warnings['candidate_truncated']} 条。",
            f"- 已排除 bridge 临时副本会话 {warnings['bridge_copy_excluded_count']} 个。",
            f"- 已排除审批复核副本会话 {warnings['approval_review_excluded_count']} 个（按 session metadata）。",
            f"- 漏触发候选筛选排除子代理任务会话 {warnings['subagent_candidate_excluded_count']} 个；实际技能读取仍计入使用证据。",
            f"- 纯图片或附件用户记录 {warnings['non_text_user_record_count']} 条，单独计数且不作为文本字段缺失。",
            f"- 无法关联到用户请求的调用证据 {warnings.get('unmapped_request_count', 0)} 条。",
            f"- 缺失完整日志且用户消息截断的 Antigravity 记录 {warnings.get('truncated_user_record_count', 0)} 条。",
            f"- JSON 解析错误 {warnings['parse_error_count']} 条；目标事件缺字段 {warnings['missing_field_count']} 条。",
            *(
                [
                    f"- T3 Antigravity `<skills>` 预算风险估算（{summary['agy_context_budget']['basis']}，估算值）："
                    f"共 {summary['agy_context_budget']['total_skills']} 个候选技能"
                    + (
                        f"（另经 skills.json 排除 {summary['agy_context_budget']['config_excluded_count']} 个）"
                        if summary["agy_context_budget"].get("config_excluded_count", 0) > 0
                        else ""
                    )
                    + f"、{summary['agy_context_budget']['total_bytes']} 字节，"
                    f"预计截断 {summary['agy_context_budget']['estimated_excluded_count']} 个。"
                ]
                if isinstance(summary.get("agy_context_budget"), dict)
                else []
            ),
            "",
        ]
    )
    return "\n".join(lines)


def write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8", newline="\n")


def audit(args: argparse.Namespace) -> dict[str, Any]:
    script_path = Path(__file__)
    window = build_audit_window(args)
    if args.skills_root:
        skill_roots = custom_skill_roots(args.skills_root)
    else:
        skill_roots = default_skill_roots(script_path)

    user = Path.home()
    codex_roots = (
        custom_roots(args.codex_sessions_root, "codex-history", "codex_history")
        if args.codex_sessions_root
        else [
            RootSpec("codex-sessions", user / ".codex" / "sessions", "codex_history"),
            RootSpec("codex-archived", user / ".codex" / "archived_sessions", "codex_history"),
        ]
    )
    claude_roots = (
        custom_roots(args.claude_projects_root, "claude-history", "claude_history")
        if args.claude_projects_root
        else [RootSpec("claude-projects", user / ".claude" / "projects", "claude_history")]
    )
    telemetry_roots = (
        custom_roots(args.claude_telemetry_root, "claude-telemetry", "claude_telemetry")
        if args.claude_telemetry_root
        else [
            RootSpec(
                "claude-telemetry",
                user / ".claude" / "telemetry",
                "claude_telemetry",
                completeness_required=False,
            )
        ]
    )
    agy_roots = (
        custom_roots(args.agy_sessions_root, "agy-history", "agy_history")
        if args.agy_sessions_root
        else [
            RootSpec(
                "agy-brain",
                user / ".gemini" / "antigravity" / "brain",
                "agy_history",
                completeness_required=False,
            ),
            RootSpec(
                "agy-t3",
                user / ".t3" / "userdata" / "providers" / "antigravity",
                "agy_history",
                completeness_required=False,
            ),
        ]
    )

    inventory, missing_skill_roots = build_inventory(skill_roots)
    _, missing_optional_skill_roots = split_missing_roots(skill_roots)
    build_trigger_terms(inventory)
    aliases = build_alias_map(inventory)
    matcher = TriggerMatcher(inventory)
    usage: dict[str, list[dict[str, Any]]] = defaultdict(list)
    candidates = CandidateCollector(args.max_candidates)
    warnings = WarningCollector()

    codex_files, codex_excluded, approval_review_excluded, codex_subagent_excluded = scan_codex_history(
        codex_roots, inventory, aliases, matcher, usage, candidates, warnings, window, args
    )
    claude_files, claude_excluded = scan_claude_history(
        claude_roots, inventory, aliases, matcher, usage, candidates, warnings, window, args
    )
    agy_files, agy_excluded, agy_subagent_excluded = scan_antigravity_history(
        agy_roots, inventory, aliases, matcher, usage, candidates, warnings, window, args
    )
    telemetry_files, loaded_counts, unmatched_loaded = scan_claude_telemetry(
        telemetry_roots, aliases, warnings, window
    )
    usage = deduplicate_usage_events(usage)
    subagent_candidate_excluded = codex_subagent_excluded | agy_subagent_excluded

    agy_context_budget: dict[str, Any] | None = None
    explicit_skills_configs = (
        [Path(p).expanduser() for p in args.agy_skills_config] if args.agy_skills_config else None
    )
    if args.agy_budget_root:
        agy_context_budget = estimate_agy_context_budget(
            Path(args.agy_budget_root).expanduser(),
            Path(args.agy_budget_display_root).expanduser() if args.agy_budget_display_root else None,
            Path(args.agy_budget_builtin_root).expanduser() if args.agy_budget_builtin_root else None,
            budget_bytes=args.agy_budget_bytes,
            skills_config_paths=explicit_skills_configs,
        )
    elif not args.skills_root:
        cfg_root, display_root, builtin_root = detect_default_agy_budget_roots(user)
        agy_context_budget = estimate_agy_context_budget(
            cfg_root,
            display_root,
            builtin_root,
            budget_bytes=args.agy_budget_bytes,
            skills_config_paths=explicit_skills_configs,
        )

    candidate_total = candidates.total
    returned_candidates = candidates.items()

    used: list[dict[str, Any]] = []
    unseen: list[dict[str, Any]] = []
    evidence: dict[str, list[dict[str, Any]]] = {}
    inventory_output: list[dict[str, Any]] = []
    for key, skill in sorted(inventory.items(), key=lambda item: item[1].name.lower()):
        events = usage.get(key, [])
        active_hosts = sorted(
            {host for location in skill.locations for host in location.get("active_hosts", [])}
        )
        if events:
            used.append(
                {
                    "skill": skill.name,
                    "active_hosts": active_hosts,
                    "codex_explicit": sum(
                        event["host"] == "codex"
                        and "explicit_user_invocation" in event.get("evidence_kinds", [])
                        for event in events
                    ),
                    "codex_observed_reads": sum(
                        event["host"] == "codex"
                        and "observed_skill_read" in event.get("evidence_kinds", [])
                        for event in events
                    ),
                    "codex_requests": sum(event["host"] == "codex" for event in events),
                    "claude_skill_calls": sum(event["host"] == "claude" for event in events),
                    "claude_requests": sum(event["host"] == "claude" for event in events),
                    "agy_explicit": sum(
                        event["host"] == "agy"
                        and "explicit_user_invocation" in event.get("evidence_kinds", [])
                        for event in events
                    ),
                    "agy_observed_reads": sum(
                        event["host"] == "agy"
                        and "observed_skill_read" in event.get("evidence_kinds", [])
                        for event in events
                    ),
                    "agy_requests": sum(event["host"] == "agy" for event in events),
                    "evidence_count": len(events),
                }
            )
            evidence[skill.name] = events
        else:
            unseen.append(
                {
                    "skill": skill.name,
                    "active_hosts": active_hosts,
                    "startup_candidate_loads": loaded_counts.get(key, 0),
                }
            )
        inventory_output.append(
            {
                "skill": skill.name,
                "locations": skill.locations,
                "active_hosts": active_hosts,
            }
        )

    redundant, hygiene_warning = possible_redundancy(
        Path(args.hygiene_summary) if args.hygiene_summary else None, inventory, usage
    )
    missing_history_roots, missing_optional_history_roots = split_missing_roots(
        [*codex_roots, *claude_roots, *telemetry_roots, *agy_roots]
    )
    # In default mode, if agy-runtime has active skills on this machine, require
    # at least one Antigravity history root to exist; otherwise block completeness.
    agy_runtime_active = any(
        any(loc.get("root_id") == "agy-runtime" for loc in skill.locations)
        for skill in inventory.values()
    )
    if (
        not args.agy_sessions_root
        and agy_runtime_active
        and not any(root.path.is_dir() for root in agy_roots)
    ):
        for root in agy_roots:
            if root.root_id in missing_optional_history_roots:
                missing_optional_history_roots.remove(root.root_id)
            if root.root_id not in missing_history_roots:
                missing_history_roots.append(root.root_id)
    warning_payload = {
        "codex_implicit_usage_not_captured": True,
        "codex_observed_skill_reads_counted": True,
        "claude_startup_candidates_not_counted_as_usage": True,
        "candidate_limit": args.max_candidates,
        "candidate_per_skill_limit": candidates.per_skill_limit,
        "candidate_total": candidate_total,
        "candidate_unique_skills": candidates.unique_skills,
        "candidate_returned": len(returned_candidates),
        "candidate_truncated": max(0, candidate_total - len(returned_candidates)),
        "bridge_copy_excluded_count": len(codex_excluded | claude_excluded | agy_excluded),
        "approval_review_excluded_count": len(approval_review_excluded),
        "subagent_candidate_excluded_count": len(subagent_candidate_excluded),
        "parse_error_count": warnings.parse_error_count,
        "parse_errors": warnings.parse_errors,
        "missing_field_count": warnings.missing_field_count,
        "missing_fields": warnings.missing_fields,
        "non_text_user_record_count": warnings.non_text_user_record_count,
        "non_text_user_records": warnings.non_text_user_records,
        "unmapped_request_count": warnings.unmapped_request_count,
        "unmapped_requests": warnings.unmapped_requests,
        "truncated_user_record_count": warnings.truncated_user_record_count,
        "truncated_user_records": warnings.truncated_user_records,
        "warning_details_truncated": (
            warnings.parse_error_count > len(warnings.parse_errors)
            or warnings.missing_field_count > len(warnings.missing_fields)
            or warnings.non_text_user_record_count > len(warnings.non_text_user_records)
            or warnings.unmapped_request_count > len(warnings.unmapped_requests)
            or warnings.truncated_user_record_count > len(warnings.truncated_user_records)
        ),
        "missing_roots": missing_skill_roots + missing_history_roots,
        "missing_optional_roots": missing_optional_skill_roots + missing_optional_history_roots,
        "unmatched_claude_startup_candidates": unmatched_loaded,
        "hygiene_summary_warning": hygiene_warning,
    }
    summary = {
        "version": AUDIT_VERSION,
        "date": args.date,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "window": window.as_dict(),
        "configuration": {
            "skill_roots": [
                {"root_id": root.root_id, "kind": root.kind, "active_hosts": list(root.active_hosts)}
                for root in skill_roots
            ],
            "codex_history_roots": [root.root_id for root in codex_roots],
            "claude_history_roots": [root.root_id for root in claude_roots],
            "claude_telemetry_roots": [root.root_id for root in telemetry_roots],
            "agy_history_roots": [root.root_id for root in agy_roots],
            "excerpt_enabled": not args.no_excerpt,
            "excerpt_chars": 0 if args.no_excerpt else args.excerpt_chars,
            "count_unit": args.count_unit,
        },
        "counts": {
            "skills": len(inventory),
            "active_skills": sum(bool(item["active_hosts"]) for item in inventory_output),
            "source_only_skills": sum(not item["active_hosts"] for item in inventory_output),
            "used_skills": len(used),
            "unseen_skills": len(unseen),
            "suspected_missed_use": len(returned_candidates),
            "possible_redundancy": len(redundant),
            "codex_history_files": codex_files,
            "claude_history_files": claude_files,
            "agy_history_files": agy_files,
            "claude_telemetry_files": telemetry_files,
            "claude_startup_candidate_loads": sum(loaded_counts.values()),
        },
        "classifications": {
            "已用": used,
            "历史内未见使用": unseen,
            "疑似漏用": returned_candidates,
            "可能冗余": redundant,
        },
        "usage_evidence": evidence,
        "skill_inventory": inventory_output,
        "claude_startup_candidate_loads": {
            inventory[key].name: count for key, count in sorted(loaded_counts.items())
        },
        "agy_context_budget": agy_context_budget,
        "warnings": warning_payload,
    }

    reports_root = Path(args.reports_root).resolve()
    summary_path = reports_root / "usage" / "manifests" / args.date / "summary.json"
    weekly_path = reports_root / "usage" / "weekly" / f"{args.date}.md"
    write_text(summary_path, json.dumps(summary, ensure_ascii=False, indent=2, sort_keys=True) + "\n")
    write_text(weekly_path, render_markdown(summary))
    return summary


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    summary = audit(args)
    if args.json:
        json.dump(summary, sys.stdout, ensure_ascii=False, indent=2, sort_keys=True)
        sys.stdout.write("\n")
    else:
        reports_root = Path(args.reports_root).resolve()
        print(f"summary: {reports_root / 'usage' / 'manifests' / args.date / 'summary.json'}")
        print(f"weekly: {reports_root / 'usage' / 'weekly' / f'{args.date}.md'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

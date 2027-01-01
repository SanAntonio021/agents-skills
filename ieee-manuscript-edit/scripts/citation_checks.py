"""Find unresolved Pandoc citation keys and paper links used in place of citations.

All functions take Markdown whose code and comments are already masked with
spaces, so returned offsets point into the original text.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path


FRONT_MATTER_RE = re.compile(r"\A---[ \t]*\r?\n.*?^(?:---|\.\.\.)[ \t]*\r?$", re.S | re.M)
KEY = r"(?:\{(?P<braced>[^{}\s]+)\}|(?P<plain>\w+(?:[:.#$%&+?<>~/-]\w+)*))"
# With a declared bibliography, Pandoc also reads a bare @key as a citation.
CITATION_RE = re.compile(r"(?<![\w.@/\\])@" + KEY)
# Without one, only the explicit [@key] form is certain to be a citation.
BRACKETED_RE = re.compile(r"(?<!\\)\[(?=-?@\w)[^\]\n]*\](?!\()")
# pandoc-crossref labels for figures, tables, equations, sections and listings.
CROSSREF_RE = re.compile(r"(?:fig|tbl|eq|sec|lst):", re.I)
MATH_RE = re.compile(r"(?<!\\)\$\$.*?(?<!\\)\$\$|(?<![\\$])\$(?=\S)[^$\n]*?(?<=\S)\$(?!\d)", re.S)
BIB_ENTRY_RE = re.compile(r"^[ \t]*@(?P<type>\w+)\s*[{(]\s*(?P<key>[^,\s{}()]+)\s*,", re.M)

LINK_RE = re.compile(
    r"(?P<image>!)?\[(?:[^\[\]]|\[[^\[\]]*\])*\]"
    r"\(\s*(?:<(?P<angle>[^<>\n]+)>|(?P<target>(?:[^\s()<>]|\([^\s()]*\))+))[^()\n]*\)"
)
URL_RE = re.compile(r"https?://(?:[^\s()<>\[\]\"'，。；、）】》]|\([^\s()]*\))+", re.I)
PAPER_URL_RE = re.compile(
    r"^https?://(?:[\w-]+\.)*(?:doi\.org|arxiv\.org|ieeexplore\.ieee\.org|sciencedirect\.com"
    r"|link\.springer\.com|nature\.com/articles|opg\.optica\.org|mdpi\.com)(?:[/:?#]|$)"
    r"|^https?://[^/]+/doi/",
    re.I,
)
PDF_RE = re.compile(r"\.pdf(?:[?#]|$)", re.I)
REFERENCE_TITLE_RE = re.compile(
    r"(?:[\dIVXLC]+(?:\.\d+)*[.、．]?\s+)?(?:补充|supplementary\s+|additional\s+)?"
    r"(?:参考文献|references|bibliography)",
    re.I,
)
# A hand-written list entry such as "[12] A. Author, ..." kept outside a titled list.
REFERENCE_ENTRY_RE = re.compile(r"^[ \t>*]*\[\d+\](?![\(:])[^\n]*", re.M)


@dataclass(frozen=True)
class Issue:
    offset: int
    evidence: str
    message: str
    blocking: bool = True


def blank(text: str, start: int, end: int) -> str:
    return text[:start] + re.sub(r"[^\r\n]", " ", text[start:end]) + text[end:]


def declared_bibliographies(text: str, base: Path) -> list[Path]:
    """Read ``bibliography`` from YAML front matter: one value, [a, b], or a dash list."""

    front = FRONT_MATTER_RE.match(text)
    if not front:
        return []
    field = re.search(
        r"^bibliography:[ \t]*(?P<value>[^\r\n]*)(?P<items>(?:\r?\n[ \t]*-[ \t]+[^\r\n]+)*)",
        front[0], re.M,
    )
    if not field:
        return []
    value = re.sub(r"(?:^|\s)#.*$", "", field["value"]).strip()
    names = value[1:-1].split(",") if value.startswith("[") else [value]
    names += re.findall(r"^[ \t]*-[ \t]+([^\r\n]+)", field["items"], re.M)
    cleaned = (name.strip().strip("\"'") for name in names)
    return [(base / name).resolve() for name in cleaned if name]


def citation_keys(text: str, *, has_bibliography: bool) -> list[tuple[int, str]]:
    front = FRONT_MATTER_RE.match(text)
    if front:
        text = blank(text, 0, front.end())
    for pattern in (MATH_RE, URL_RE):
        text = pattern.sub(lambda match: re.sub(r"[^\r\n]", " ", match[0]), text)
    spans = (
        [(0, len(text))] if has_bibliography
        else [match.span() for match in BRACKETED_RE.finditer(text)]
    )
    keys = []
    for start, end in spans:
        for match in CITATION_RE.finditer(text, start, end):
            key = match["braced"] or match["plain"]
            if not CROSSREF_RE.match(key):
                keys.append((match.start(), key))
    return keys


def key_issues(text: str, bibliographies: list[Path]) -> list[Issue]:
    """Report cited keys that do not match exactly one entry."""

    keys = citation_keys(text, has_bibliography=bool(bibliographies))
    if not keys:
        return []
    first = keys[0][0]
    if not bibliographies:
        return [Issue(first, f"@{keys[0][1]}", "Citation keys are used but no input declares a bibliography in its front matter.")]
    counts: dict[str, int] = {}
    issues = []
    for path in bibliographies:
        if path.suffix.lower() != ".bib":
            issues.append(Issue(first, path.name, "Only .bib files can be checked; verify the keys against this file separately.", blocking=False))
            continue
        try:
            content = path.read_text(encoding="utf-8-sig")
        except (OSError, UnicodeError) as exc:
            issues.append(Issue(first, path.name, f"The declared bibliography cannot be read: {type(exc).__name__}."))
            continue
        for entry in BIB_ENTRY_RE.finditer(content):
            if entry["type"].lower() not in {"comment", "string", "preamble"}:
                counts[entry["key"]] = counts.get(entry["key"], 0) + 1
    if issues:
        return issues
    for offset, key in keys:
        count = counts.get(key, 0)
        if count != 1:
            problem = "has no entry" if not count else f"has {count} entries"
            issues.append(Issue(offset, f"@{key}", f"Citation key {problem} in the declared bibliography."))
    return issues


def paper_links(text: str, headings) -> list[Issue]:
    """List links to papers in the body, leaving reference lists and images alone."""

    front = FRONT_MATTER_RE.match(text)
    if front:
        text = blank(text, 0, front.end())
    for index, heading in enumerate(headings):
        if REFERENCE_TITLE_RE.fullmatch(heading.title.strip(" *_`")):
            end = next((h.start for h in headings[index + 1:] if h.level <= heading.level), len(text))
            text = blank(text, heading.start, end)
    for entry in list(REFERENCE_ENTRY_RE.finditer(text)):
        text = blank(text, *entry.span())
    message = "A paper link in the body does not replace a citation. Use [@key], or keep the link if it points to data, code or another non-paper source."
    found = []
    for match in list(LINK_RE.finditer(text)):
        target = match["angle"] or match["target"]
        if not match["image"] and (PAPER_URL_RE.search(target) or PDF_RE.search(target)):
            found.append(Issue(match.start(), match[0], message))
        text = blank(text, *match.span())
    for match in URL_RE.finditer(text):
        if PAPER_URL_RE.search(match[0]) or PDF_RE.search(match[0].rstrip(".,;:")):
            found.append(Issue(match.start(), match[0], message))
    return sorted(found, key=lambda issue: issue.offset)

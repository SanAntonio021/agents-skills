#!/usr/bin/env python3
"""Read-only convention audit for English SCI/IEEE manuscripts.

The linter is intentionally conservative. It identifies deterministic repair
candidates but never edits the manuscript. Ambiguous wording, image semantics,
scientific qualifiers, and semantic repetition remain review items.
"""

from __future__ import annotations

import argparse
import bisect
import hashlib
import json
import re
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable, Sequence

if __name__ == "__main__":
    # Keep the installed skill read-only even when the caller omits -B.
    sys.dont_write_bytecode = True

import citation_checks
import terminology_table


SCHEMA_VERSION = "1.0"
FORMAT_BY_SUFFIX = {".md": "markdown", ".markdown": "markdown", ".tex": "latex"}
CATEGORY_NAMES = (
    "safe_findings",
    "review_candidates",
    "protected_qualifiers",
    "unresolved",
)

TOKEN_RE = re.compile(r"\b[A-Za-z0-9]+(?:[-/][A-Za-z0-9]+)*\b")
PAREN_ACRONYM_RE = re.compile(r"\((?P<acronym>[A-Za-z0-9][A-Za-z0-9-]{1,24})\)")
SENTENCE_RE = re.compile(r"[^.!?\n][^.!?]*[.!?](?=\s|$)")
NEGATION_SENTENCE_RE = re.compile(
    r'''[^.!?]+[.!?]+(?:["'\u201d\u2019)\]}*_]+)?(?=\s|$)''',
    re.S,
)
NO_NUMBER_RE = re.compile(
    r"\b(?i:No)(?P<period>\.)(?=\s*(?:"
    r"\d+[A-Za-z0-9-]*|"
    r"(?=[A-Za-z0-9-]*[A-Za-z])(?=[A-Za-z0-9-]*\d)[A-Za-z0-9-]+|"
    r"[IVXLCDM]+"
    r")\b)"
)
FIXED_INDIRECT_PATTERNS = (
    re.compile(r"\bby\s+no\s+means\b", re.I),
    re.compile(r"\bnot\s+without\b", re.I),
    re.compile(
        r"\bnot\s+(?:uncommon|infrequent|infrequently|insignificant|"
        r"negligible|impossible|unreasonable|unlikely|atypical)\b",
        re.I,
    ),
    re.compile(
        r"\b(?:cannot|can['\u2019]t)\s+be\s+"
        r"(?:excluded|ruled\s+out|ignored|discounted|overlooked)\b",
        re.I,
    ),
)
NEGATIVE_AUXILIARY_PATTERNS = (
    re.compile(
        r"\b(?:am|is|are|was|were|be|been|being|do|does|did|has|have|had|"
        r"can|could|may|might|must|shall|should|will|would|need|dare)\s+not\b",
        re.I,
    ),
    re.compile(
        r"\b(?:cannot|can['\u2019]t|couldn['\u2019]t|don['\u2019]t|doesn['\u2019]t|"
        r"didn['\u2019]t|isn['\u2019]t|aren['\u2019]t|wasn['\u2019]t|weren['\u2019]t|"
        r"hasn['\u2019]t|haven['\u2019]t|hadn['\u2019]t|won['\u2019]t|wouldn['\u2019]t|"
        r"shouldn['\u2019]t|mustn['\u2019]t|mightn['\u2019]t|needn['\u2019]t|"
        r"shan['\u2019]t)\b",
        re.I,
    ),
)
ATOMIC_NEGATIVE_PATTERNS = (
    re.compile(r"\bunable\s+to\b", re.I),
    re.compile(r"\black(?:s|ed|ing)?\b", re.I),
    re.compile(r"\babsence\s+of\b", re.I),
    re.compile(r"\binsufficient\s+evidence\b", re.I),
    re.compile(r"\b(?:not|no|never|without|neither|nor)\b", re.I),
)
FAIL_TO_PATTERN = re.compile(
    r"\b(?P<fail>fail(?:s|ed|ing)?)\b.*?\b(?P<to>to)\b",
    re.I | re.S,
)

COMMON_EXEMPT_ACRONYMS = {
    "ASCII",
    "DOI",
    "HTML",
    "IEEE",
    "JSON",
    "ORCID",
    "PDF",
    "SCI",
    "URL",
    "UTF",
    "XML",
    "HZ",
    "KHZ",
    "MHZ",
    "GHZ",
    "THZ",
    "BAUD",
    "KBAUD",
    "MBAUD",
    "GBAUD",
    "DB",
    "DBM",
    "DBI",
}

DEFENSIVE_PATTERNS = (
    re.compile(r"\bit (?:should|must) be (?:noted|emphasized) that\b", re.I),
    re.compile(r"\bit is (?:important|interesting|worthwhile|worth) (?:to note|noting) that\b", re.I),
    re.compile(r"\bit can be seen that\b", re.I),
    re.compile(r"\bthe following (?:discussion|section|analysis) (?:focuses on|presents|describes)\b", re.I),
    re.compile(r"\bfor the sake of completeness\b", re.I),
    re.compile(r"\bwe do not claim that\b", re.I),
    re.compile(r"\bthe contribution of (?:this|the present) (?:paper|work) (?:lies|is)\b", re.I),
    re.compile(
        r"\b(?:fig(?:ure)?\.?|table)\s+[A-Z0-9]+\s+"
        r"(?:shows?|presents?|illustrates?|summarizes?)\s+(?:the\s+)?"
        r"(?:results?|comparison|setup|procedure)\s*[.,;:]",
        re.I,
    ),
)

PROTECTED_PATTERNS = (
    re.compile(r"\bunder (?:the )?(?:tested|measured|considered|assumed|experimental) conditions?\b", re.I),
    re.compile(r"\b(?:assuming|subject to|limited to|within the tested range)\b", re.I),
    re.compile(r"\b(?:comparison benchmark|for comparison|relative to the benchmark)\b", re.I),
    re.compile(r"\b(?:confidence|credible|uncertainty) intervals?\b", re.I),
    re.compile(r"\b(?:standard deviation|standard error|error bars?|interquartile range|IQR)\b", re.I),
    re.compile(r"\b(?:a limitation|limitations? of (?:this|the) (?:study|experiment|setup))\b", re.I),
)

VERBATIM_ENVIRONMENTS = {"verbatim", "Verbatim", "lstlisting", "minted"}
LATEX_MATH_ENVIRONMENTS = {
    "math",
    "displaymath",
    "equation",
    "equation*",
    "align",
    "align*",
    "alignat",
    "alignat*",
    "gather",
    "gather*",
    "multline",
    "multline*",
}
LATEX_NON_BODY_ENVIRONMENTS = {
    "thebibliography",
    "acknowledgment",
    "acknowledgments",
    "acknowledgement",
    "acknowledgements",
    "keywords",
    "IEEEkeywords",
}
LATEX_OPAQUE_ENVIRONMENTS = (
    VERBATIM_ENVIRONMENTS | LATEX_MATH_ENVIRONMENTS | LATEX_NON_BODY_ENVIRONMENTS
)
LATEX_CAPTION_CONFIG_COMMANDS = {
    "captionsetup",
    "captionstyle",
    "captionlabelfont",
    "captiontextfont",
}


@dataclass(frozen=True)
class Scope:
    scope_id: str
    kind: str
    text: str
    start_offset: int


@dataclass(frozen=True)
class Definition:
    acronym: str
    key: str
    full_form: str
    source_form: str
    source_form_safe: bool
    normalized_full_form: str
    scope_id: str
    full_start: int
    acronym_start: int
    paren_start: int
    paren_end: int


@dataclass(frozen=True)
class Sentence:
    scope_id: str
    paragraph: int
    start: int
    end: int
    text: str
    words: tuple[str, ...]


@dataclass(frozen=True)
class SentenceUnit:
    scope_id: str
    start: int
    end: int
    source_text: str
    visible_text: str


@dataclass(frozen=True)
class MarkdownHeading:
    start: int
    content_start: int
    end: int
    level: int
    title: str


@dataclass(frozen=True)
class NegativeHit:
    start: int
    end: int
    text: str
    category: str


@dataclass(frozen=True)
class AcronymOccurrence:
    token: str
    start: int
    end: int


class SourceMap:
    def __init__(self, text: str) -> None:
        self.text = text
        self.line_starts = [0]
        self.line_starts.extend(match.end() for match in re.finditer(r"\n", text))

    def point(self, offset: int) -> tuple[int, int]:
        bounded = max(0, min(offset, len(self.text)))
        index = bisect.bisect_right(self.line_starts, bounded) - 1
        return index + 1, bounded - self.line_starts[index] + 1

    def span(self, start: int, end: int) -> dict[str, int]:
        start_line, start_column = self.point(start)
        end_line, end_column = self.point(end)
        return {
            "start_line": start_line,
            "start_column": start_column,
            "end_line": end_line,
            "end_column": end_column,
        }


def sha256_bytes(payload: bytes) -> str:
    return hashlib.sha256(payload).hexdigest()


def replace_range(buffer: list[str], start: int, end: int) -> None:
    for index in range(max(0, start), min(end, len(buffer))):
        if buffer[index] not in "\r\n":
            buffer[index] = " "


def mask_matches(text: str, patterns: Sequence[re.Pattern[str]]) -> str:
    buffer = list(text)
    for pattern in patterns:
        for match in pattern.finditer(text):
            replace_range(buffer, match.start(), match.end())
    return "".join(buffer)


def mask_markdown_code_spans(text: str) -> str:
    """Mask Markdown code spans while preserving offsets and line breaks."""

    buffer = list(text)
    runs = list(re.finditer(r"`+", text))
    index = 0
    while index < len(runs):
        opening = runs[index]
        delimiter_length = opening.end() - opening.start()
        closing_index = index + 1
        while closing_index < len(runs):
            closing = runs[closing_index]
            if closing.end() - closing.start() == delimiter_length:
                replace_range(buffer, opening.start(), closing.end())
                index = closing_index + 1
                break
            closing_index += 1
        else:
            index += 1
    return "".join(buffer)


MARK_TAG = re.compile(r"</?mark\b[^>]*>", re.I)
SIM_SOURCES = r"(?:模拟数据来源|Simulated Data Sources)(?:\s*[（(][^）)\n]*[）)])?"


def mask_inline_markup(text: str, *, markdown: bool) -> str:
    if markdown:
        text = mask_markdown_code_spans(text)
    patterns = (
        re.compile(r"\[@[^\]\n]+\]"),
        re.compile(r"\$\$.*?\$\$", re.S),
        re.compile(r"\$[^$\n]+\$"),
        re.compile(r"\\\[.*?\\\]", re.S),
        re.compile(r"\\\(.*?\\\)", re.S),
        re.compile(r"https?://\S+"),
        re.compile(r"\\(?:cite|citep|citet|ref|eqref|label|url|href|includegraphics|bibliography|bibliographystyle)\*?(?:\[[^\]]*\])?\{[^{}]*\}"),
        re.compile(r"\\[A-Za-z@]+\*?"),
    )
    if markdown:
        patterns += (MARK_TAG, re.compile(r"\]\((?:[^()\n]|\([^()\n]*\))*\)"),)
    return mask_matches(text, patterns)


def is_escaped(text: str, position: int) -> bool:
    count = 0
    position -= 1
    while position >= 0 and text[position] == "\\":
        count += 1
        position -= 1
    return count % 2 == 1


def mask_markdown_fences(text: str) -> tuple[str, int | None]:
    buffer = list(text)
    offset = 0
    fenced = False
    fence_character = ""
    fence_length = 0
    fence_start: int | None = None
    for line in text.splitlines(keepends=True):
        if fenced:
            closing = re.match(
                rf"^ {{0,3}}{re.escape(fence_character)}{{{fence_length},}}[ \t]*(?:\r?\n)?$",
                line,
            )
            if closing:
                fenced = False
                fence_character = ""
                fence_length = 0
                fence_start = None
            replace_range(buffer, offset, offset + len(line))
        else:
            opening = re.match(r"^(?P<indent> {0,3})(?P<fence>`{3,}|~{3,})(?P<info>[^\r\n]*)", line)
            if opening:
                fence = opening.group("fence")
                info = opening.group("info")
                if fence[0] == "`" and "`" in info:
                    offset += len(line)
                    continue
                fenced = True
                fence_character = fence[0]
                fence_length = len(fence)
                fence_start = offset + len(opening.group("indent"))
                replace_range(buffer, offset, offset + len(line))
        offset += len(line)
    return "".join(buffer), fence_start


def mask_markdown_html_comments(text: str) -> tuple[str, int | None]:
    buffer = list(text)
    cursor = 0
    while True:
        start = text.find("<!--", cursor)
        if start == -1:
            return "".join(buffer), None
        close = text.find("-->", start + 4)
        if close == -1:
            replace_range(buffer, start, len(text))
            return "".join(buffer), start
        replace_range(buffer, start, close + 3)
        cursor = close + 3


def mask_markdown_raw_html(text: str) -> tuple[str, list[tuple[str, int]]]:
    """Mask raw HTML tables, code blocks, and headings while preserving offsets."""

    buffer = list(text)
    stack: list[tuple[str, int]] = []
    token = re.compile(
        r"<\s*(?P<close>/)?\s*(?P<tag>table|pre|code|h[1-6])\b[^>]*>",
        re.I,
    )
    for match in token.finditer(text):
        tag = match.group("tag").lower()
        if not match.group("close"):
            if match.group(0).rstrip().endswith("/>"):
                replace_range(buffer, match.start(), match.end())
            else:
                stack.append((tag, match.start()))
            continue
        matching_index = next(
            (
                index
                for index in range(len(stack) - 1, -1, -1)
                if stack[index][0] == tag
            ),
            None,
        )
        if matching_index is None:
            continue
        start = stack[matching_index][1]
        replace_range(buffer, start, match.end())
        del stack[matching_index:]
    for _, start in stack:
        replace_range(buffer, start, len(buffer))
    return "".join(buffer), stack


def mask_markdown_indented_code(text: str) -> str:
    buffer = list(text)
    offset = 0
    for line in text.splitlines(keepends=True):
        if re.match(r"^(?: {4}|\t)", line):
            replace_range(buffer, offset, offset + len(line))
        offset += len(line)
    return "".join(buffer)


def parse_markdown_headings(text: str) -> list[MarkdownHeading]:
    lines: list[tuple[int, int, str]] = []
    offset = 0
    for line in text.splitlines(keepends=True):
        lines.append((offset, offset + len(line), line))
        offset += len(line)

    headings: list[MarkdownHeading] = []
    atx_lines: set[int] = set()
    for index, (start, end, line) in enumerate(lines):
        raw = line.rstrip("\r\n")
        match = re.match(
            r"^ {0,3}(?P<marks>#{1,6})(?:[ \t]+|$)(?P<title>.*)$",
            raw,
        )
        if match:
            title = re.sub(r"[ \t]+#+[ \t]*$", "", match.group("title")).strip()
            level = len(match.group("marks"))
        else:
            match = re.match(r"^ {0,3}\*\*(?P<title>[^*\n]+)\*\*[ \t]*$", raw)
            if not match:
                continue
            title = match.group("title").strip()
            if title.casefold() not in {
                "abstract",
                "摘要",
                "keywords",
                "key words",
                "关键词",
                "关键字",
                "references",
                "bibliography",
                "acknowledgments",
                "acknowledgements",
                "参考文献",
                "致谢",
                "鸣谢",
            }:
                continue
            level = 2
        headings.append(
            MarkdownHeading(start, end, end, level, title)
        )
        atx_lines.add(index)

    for index in range(1, len(lines)):
        start, end, line = lines[index]
        underline = re.match(
            r"^ {0,3}(?P<marks>=+|-+)[ \t]*$", line.rstrip("\r\n")
        )
        if not underline or index - 1 in atx_lines:
            continue
        title_start, _, title_line = lines[index - 1]
        title = title_line.rstrip("\r\n").strip()
        if not title or re.match(r"^ {0,3}(?:[-+*]|\d+[.)])\s+", title_line):
            continue
        level = 1 if underline.group("marks").startswith("=") else 2
        headings.append(MarkdownHeading(title_start, end, end, level, title))

    return sorted(headings, key=lambda item: (item.start, item.end, item.level))


def mask_markdown_headings(
    text: str, headings: Sequence[MarkdownHeading] | None = None
) -> str:
    buffer = list(text)
    for heading in headings or parse_markdown_headings(text):
        replace_range(buffer, heading.start, heading.end)
    return "".join(buffer)


def markdown_named_section_ranges(
    text: str, headings: Sequence[MarkdownHeading] | None = None
) -> list[tuple[int, int]]:
    parsed = list(headings or parse_markdown_headings(text))
    excluded = re.compile(
        r"^(?:references|bibliography|acknowledg(?:e)?ments?|keywords|key\s*words|"
        rf"关键词|关键字|参考文献|致谢|鸣谢|{SIM_SOURCES})$",
        re.I,
    )
    ranges: list[tuple[int, int]] = []
    for index, heading in enumerate(parsed):
        title = heading.title.strip(" *_`")
        if not excluded.fullmatch(title):
            continue
        end = len(text)
        for later in parsed[index + 1 :]:
            if later.level <= heading.level:
                end = later.start
                break
        ranges.append((heading.start, end))
    return ranges


def find_line_end(text: str, offset: int) -> int:
    newline = text.find("\n", offset)
    return len(text) if newline == -1 else newline


def find_paragraph_end(text: str, offset: int) -> int:
    match = re.search(r"\n\s*\n|\n\s*#{1,6}\s+", text[offset:])
    return len(text) if not match else offset + match.start()


def parse_markdown(
    text: str, source_map: SourceMap, path: str
) -> tuple[list[Scope], list[dict[str, object]]]:
    fence_visible, unclosed_fence = mask_markdown_fences(text)
    comment_visible, unclosed_comment = mask_markdown_html_comments(fence_visible)
    html_visible, unclosed_html = mask_markdown_raw_html(comment_visible)
    prose_visible = mask_markdown_indented_code(html_visible)
    headings = parse_markdown_headings(prose_visible)
    content_buffer = list(mask_markdown_headings(prose_visible, headings))
    scopes: list[Scope] = []
    unresolved: list[dict[str, object]] = []

    if unclosed_fence is not None:
        unresolved.append(
            unresolved_finding(
                path,
                source_map,
                unclosed_fence,
                "MARKDOWN_UNCLOSED_FENCE",
                "A fenced code block is not closed; the fenced remainder was not audited.",
                text[unclosed_fence : find_line_end(text, unclosed_fence)],
            )
        )

    if unclosed_comment is not None:
        unresolved.append(
            unresolved_finding(
                path,
                source_map,
                unclosed_comment,
                "MARKDOWN_UNCLOSED_HTML_COMMENT",
                "An HTML comment is not closed; the commented remainder was not audited.",
                text[unclosed_comment : find_line_end(text, unclosed_comment)],
            )
        )

    for tag, offset in unclosed_html:
        unresolved.append(
            unresolved_finding(
                path,
                source_map,
                offset,
                "MARKDOWN_UNCLOSED_RAW_HTML",
                "A raw HTML block is not closed; the remaining block was not audited.",
                text[offset : find_line_end(text, offset)],
            )
        )

    for start, end in markdown_named_section_ranges(prose_visible, headings):
        replace_range(content_buffer, start, end)
    reference_definition = re.compile(r"(?m)^ {0,3}\[[^\]\n]+\]:[^\n]*(?:\n|$)")
    for match in reference_definition.finditer(prose_visible):
        replace_range(content_buffer, match.start(), match.end())
    masked = "".join(content_buffer)
    body_buffer = list(masked)

    abstract_range: tuple[int, int] | None = None
    heading = next(
        (
            item
            for item in headings
            if item.title.strip(" *_`").casefold() in {"abstract", "摘要"}
        ),
        None,
    )
    if heading:
        replace_range(body_buffer, 0, heading.start)
        start = heading.content_start
        next_heading = next(
            (item for item in headings if item.start >= start),
            None,
        )
        end = len(text) if not next_heading else next_heading.start
        abstract_range = (start, end)
    else:
        inline = re.search(
            r"(?im)^\s*(?:\*\*)?(?:abstract|摘要)(?:\*\*)?\s*[\-:\u2014：]\s*",
            prose_visible,
        )
        if inline:
            replace_range(body_buffer, 0, inline.start())
            start = inline.end()
            abstract_range = (start, find_paragraph_end(text, start))

    if abstract_range:
        start, end = abstract_range
        scopes.append(Scope("abstract", "abstract", masked[start:end], start))
        replace_range(body_buffer, start, end)

    if not abstract_range:
        inline_abstract = re.search(
            r"(?im)^\s*(?:\*\*)?摘要(?:\*\*)?\s*[：:]\s*",
            prose_visible,
        )
        if inline_abstract:
            start = inline_abstract.end()
            end = find_paragraph_end(text, start)
            scopes.append(Scope("abstract", "abstract", masked[start:end], start))
            replace_range(body_buffer, inline_abstract.start(), end)

    caption_ranges: list[tuple[int, int]] = []
    image_pattern = re.compile(
        r"!\[(?P<caption>[^\]\n]*)\](?:\([^\n)]*\)|\[[^\]\n]*\])?"
    )
    for index, match in enumerate(image_pattern.finditer(masked), start=1):
        start, end = match.span("caption")
        scopes.append(Scope(f"figure_caption:{index}", "caption", text[start:end], start))
        caption_ranges.append(match.span())

    raw_caption = re.compile(
        r"(?im)^\s*(?:\*\*|\*|_)?(?P<caption>(?:(?:fig(?:ure)?\.?\s*"
        r"[A-Z0-9]+(?:\s*\([A-Za-z0-9]+\))*)|"
        r"(?:table\s+[A-Z0-9]+(?:\s*\([A-Za-z0-9]+\))*))\s*[.:]\s*.+?)"
        r"(?:\*\*|\*|_)?\s*$"
    )
    raw_index = len(caption_ranges)
    for match in raw_caption.finditer(masked):
        if any(start <= match.start() < end for start, end in caption_ranges):
            continue
        raw_index += 1
        start, end = match.span("caption")
        kind = "table_caption" if text[start:end].lstrip().lower().startswith("table") else "caption"
        scopes.append(Scope(f"{kind}:{raw_index}", kind, text[start:end], start))
        caption_ranges.append(match.span())

    chinese_caption = re.compile(
        r"(?im)^\s*(?P<caption>(?P<label>[图表])\s*\d+(?:\s*[（(][A-Za-z0-9]+[）)])?"
        r"\s*(?:[：:.、]|\s)\s*.+?)\s*$"
    )
    for match in chinese_caption.finditer(masked):
        if any(start <= match.start() < end for start, end in caption_ranges):
            continue
        raw_index += 1
        start, end = match.span("caption")
        kind = "table_caption" if match.group("label") == "表" else "caption"
        scopes.append(Scope(f"{kind}:{raw_index}", kind, text[start:end], start))
        caption_ranges.append(match.span())

    for start, end in caption_ranges:
        replace_range(body_buffer, start, end)

    scopes.append(Scope("body", "body", "".join(body_buffer), 0))
    scopes.sort(key=lambda item: (item.start_offset, item.scope_id))
    return scopes, unresolved


def mask_latex_opaque(text: str) -> tuple[str, list[tuple[str, int]]]:
    buffer = list(text)
    unclosed: list[tuple[str, int]] = []
    active_env: str | None = None
    active_start = 0
    offset = 0
    for line in text.splitlines(keepends=True):
        if active_env:
            comment_at = None
            for index, char in enumerate(line):
                if char == "%" and not is_escaped(line, index):
                    comment_at = index
                    break
            visible_end = len(line) if comment_at is None else comment_at
            if comment_at is not None:
                replace_range(buffer, offset + comment_at, offset + len(line))
            visible = line[:visible_end]
            closing = re.search(rf"\\end\{{{re.escape(active_env)}\}}", visible)
            if closing:
                replace_range(buffer, offset, offset + closing.end())
                active_env = None
            else:
                replace_range(buffer, offset, offset + len(line))
            offset += len(line)
            continue

        comment_at = None
        for index, char in enumerate(line):
            if char == "%" and not is_escaped(line, index):
                comment_at = index
                break
        visible_end = len(line) if comment_at is None else comment_at
        if comment_at is not None:
            replace_range(buffer, offset + comment_at, offset + len(line))
        visible = line[:visible_end]
        opaque_names = "|".join(
            re.escape(name) for name in sorted(LATEX_OPAQUE_ENVIRONMENTS, key=len, reverse=True)
        )
        begin = re.search(rf"\\begin\{{(?P<env>{opaque_names})\}}", visible)
        if begin:
            env = begin.group("env")
            closing = re.search(rf"\\end\{{{re.escape(env)}\}}", visible[begin.end() :])
            if closing:
                close_end = begin.end() + closing.end()
                replace_range(buffer, offset + begin.start(), offset + close_end)
            else:
                replace_range(buffer, offset + begin.start(), offset + len(line))
                active_env = env
                active_start = offset + begin.start()
        offset += len(line)
    if active_env:
        unclosed.append((active_env, active_start))
    return "".join(buffer), unclosed


def mask_latex_inline_verbatim(text: str) -> tuple[str, list[tuple[str, int]]]:
    buffer = list(text)
    unclosed: list[tuple[str, int]] = []
    command = re.compile(
        r"\\(?P<name>verb\*?|lstinline\*?|mintinline\*?)(?![A-Za-z@])"
    )
    for match in command.finditer(text):
        name = match.group("name").rstrip("*")
        cursor = match.end()
        if name != "verb":
            while cursor < len(text) and text[cursor] in " \t":
                cursor += 1
            if cursor < len(text) and text[cursor] == "[":
                options_end = scan_balanced(text, cursor, "[", "]")
                if options_end is None:
                    line_end = find_line_end(text, cursor)
                    replace_range(buffer, match.start(), line_end)
                    unclosed.append((name, match.start()))
                    continue
                cursor = options_end + 1
                while cursor < len(text) and text[cursor] in " \t":
                    cursor += 1
        if name == "mintinline":
            if cursor >= len(text) or text[cursor] != "{":
                line_end = find_line_end(text, cursor)
                replace_range(buffer, match.start(), line_end)
                unclosed.append((name, match.start()))
                continue
            language_end = scan_balanced(text, cursor, "{", "}")
            if language_end is None:
                line_end = find_line_end(text, cursor)
                replace_range(buffer, match.start(), line_end)
                unclosed.append((name, match.start()))
                continue
            cursor = language_end + 1
            while cursor < len(text) and text[cursor] in " \t":
                cursor += 1

        line_end = find_line_end(text, match.end())
        if cursor >= line_end or text[cursor].isspace() or text[cursor].isalnum():
            replace_range(buffer, match.start(), line_end)
            unclosed.append((name, match.start()))
            continue
        if text[cursor] == "{":
            close = scan_balanced(text, cursor, "{", "}")
            if close is None or close > line_end:
                replace_range(buffer, match.start(), line_end)
                unclosed.append((name, match.start()))
                continue
            replace_range(buffer, match.start(), close + 1)
            continue
        delimiter = text[cursor]
        close = text.find(delimiter, cursor + 1)
        if close == -1 or close > line_end:
            replace_range(buffer, match.start(), line_end)
            unclosed.append((name, match.start()))
            continue
        replace_range(buffer, match.start(), close + 1)
    return "".join(buffer), unclosed


def scan_balanced(text: str, start: int, opening: str, closing: str) -> int | None:
    if start >= len(text) or text[start] != opening:
        return None
    depth = 0
    for index in range(start, len(text)):
        char = text[index]
        if is_escaped(text, index):
            continue
        if char == opening:
            depth += 1
        elif char == closing:
            depth -= 1
            if depth == 0:
                return index
    return None


def mask_custom_caption_definitions(
    text: str,
    path: str,
    source_map: SourceMap,
) -> tuple[str, list[dict[str, object]], set[str]]:
    """Mask command definitions that wrap ``\\caption`` and report them.

    Phase 1 cannot determine the scope or rendering semantics of user-defined
    caption commands. Masking their definitions also prevents a nested
    ``\\caption{#1}`` template from being mistaken for a manuscript caption.
    """

    buffer = list(text)
    unresolved: list[dict[str, object]] = []
    custom_names: set[str] = set()
    command = re.compile(
        r"\\(?:newcommand|renewcommand|providecommand|DeclareRobustCommand)\*?\s*"
        r"(?:\{\\(?P<braced>[A-Za-z@]+)\}|\\(?P<plain>[A-Za-z@]+))"
    )
    for match in command.finditer(text):
        cursor = match.end()
        while cursor < len(text) and text[cursor].isspace():
            cursor += 1
        while cursor < len(text) and text[cursor] == "[":
            optional_end = scan_balanced(text, cursor, "[", "]")
            if optional_end is None:
                break
            cursor = optional_end + 1
            while cursor < len(text) and text[cursor].isspace():
                cursor += 1
        if cursor >= len(text) or text[cursor] != "{":
            continue
        definition_end = scan_balanced(text, cursor, "{", "}")
        if definition_end is None:
            continue
        definition = text[cursor + 1 : definition_end]
        if not re.search(r"\\caption(?![A-Za-z@])", definition):
            continue
        name = match.group("braced") or match.group("plain") or "unknown"
        custom_names.add(name)
        unresolved.append(
            unresolved_finding(
                path,
                source_map,
                match.start(),
                "LATEX_CUSTOM_CAPTION",
                "A user-defined caption command is outside the deterministic Phase 1 parser.",
                rf"\{name}",
            )
        )
        replace_range(buffer, match.start(), definition_end + 1)
    return "".join(buffer), unresolved, custom_names


def latex_command_call_end(text: str, start: int, name_end: int) -> int:
    cursor = name_end
    while cursor < len(text) and text[cursor].isspace():
        cursor += 1
    while cursor < len(text) and text[cursor] == "[":
        optional_end = scan_balanced(text, cursor, "[", "]")
        if optional_end is None:
            return find_line_end(text, cursor)
        cursor = optional_end + 1
        while cursor < len(text) and text[cursor].isspace():
            cursor += 1
    consumed_argument = False
    while cursor < len(text) and text[cursor] == "{":
        argument_end = scan_balanced(text, cursor, "{", "}")
        if argument_end is None:
            return len(text)
        consumed_argument = True
        cursor = argument_end + 1
        while cursor < len(text) and text[cursor].isspace():
            cursor += 1
    return cursor if consumed_argument else max(name_end, find_line_end(text, start))


def latex_excluded_tail_start(text: str) -> int | None:
    excluded = re.compile(
        r"^(?:references|bibliography|acknowledg(?:e)?ments?|参考文献|致谢|鸣谢)$",
        re.I,
    )
    section = re.compile(r"\\section\*?(?![A-Za-z@])")
    starts: list[int] = []
    for match in section.finditer(text):
        cursor = match.end()
        while cursor < len(text) and text[cursor].isspace():
            cursor += 1
        if cursor >= len(text) or text[cursor] != "{":
            continue
        end = scan_balanced(text, cursor, "{", "}")
        if end is None:
            continue
        raw_title = text[cursor + 1 : end]
        title = re.sub(r"\\[A-Za-z@]+\*?", "", raw_title)
        title = re.sub(r"[{}]", "", title).strip()
        if excluded.fullmatch(title):
            starts.append(match.start())
    return min(starts) if starts else None


def unresolved_finding(
    path: str,
    source_map: SourceMap,
    offset: int,
    rule_id: str,
    message: str,
    evidence: str,
    scope: str = "document",
) -> dict[str, object]:
    line, _ = source_map.point(offset)
    return {
        "rule_id": rule_id,
        "check": "parser",
        "path": path,
        "line": line,
        "scope": scope,
        "message": message,
        "evidence": evidence,
    }


def audit_latex_environment_balance(
    text: str,
    path: str,
    source_map: SourceMap,
) -> list[dict[str, object]]:
    """Report malformed standard environments that Phase 1 cannot audit safely."""

    findings: list[dict[str, object]] = []
    stack: list[tuple[str, int]] = []
    environment = re.compile(
        r"\\(?P<kind>begin|end)\s*\{(?P<name>[A-Za-z@]+\*?)\}"
    )
    for match in environment.finditer(text):
        name = match.group("name")
        if name.lower() == "abstract":
            continue
        if match.group("kind") == "begin":
            stack.append((name, match.start()))
            continue
        if stack and stack[-1][0] == name:
            stack.pop()
            continue

        matching_index = next(
            (index for index in range(len(stack) - 1, -1, -1) if stack[index][0] == name),
            None,
        )
        if matching_index is None:
            findings.append(
                unresolved_finding(
                    path,
                    source_map,
                    match.start(),
                    "LATEX_UNMATCHED_ENVIRONMENT_END",
                    "An environment ends without a matching visible begin command.",
                    match.group(0),
                )
            )
            continue

        expected = stack[-1][0]
        findings.append(
            unresolved_finding(
                path,
                source_map,
                match.start(),
                "LATEX_MISMATCHED_ENVIRONMENT",
                "LaTeX environments close out of order; the affected structure was not audited reliably.",
                rf"expected \end{{{expected}}}, found {match.group(0)}",
            )
        )
        for dangling_name, dangling_offset in stack[matching_index + 1 :]:
            findings.append(
                unresolved_finding(
                    path,
                    source_map,
                    dangling_offset,
                    "LATEX_UNCLOSED_ENVIRONMENT",
                    "A LaTeX environment is not closed.",
                    rf"\begin{{{dangling_name}}}",
                )
            )
        del stack[matching_index:]

    for name, offset in stack:
        findings.append(
            unresolved_finding(
                path,
                source_map,
                offset,
                "LATEX_UNCLOSED_ENVIRONMENT",
                "A LaTeX environment is not closed.",
                rf"\begin{{{name}}}",
            )
        )
    return findings


def parse_latex(
    text: str, source_map: SourceMap, path: str
) -> tuple[list[Scope], list[dict[str, object]]]:
    masked, unclosed_envs = mask_latex_opaque(text)
    scopes: list[Scope] = []
    unresolved: list[dict[str, object]] = []

    for env, offset in unclosed_envs:
        rule_id = (
            "LATEX_UNCLOSED_VERBATIM"
            if env in VERBATIM_ENVIRONMENTS
            else "LATEX_UNCLOSED_OPAQUE_ENVIRONMENT"
        )
        unresolved.append(
            unresolved_finding(
                path,
                source_map,
                offset,
                rule_id,
                "An opaque LaTeX environment is not closed; later content was not audited.",
                env,
            )
        )

    masked, unclosed_verbs = mask_latex_inline_verbatim(masked)
    for command_name, offset in unclosed_verbs:
        unresolved.append(
            unresolved_finding(
                path,
                source_map,
                offset,
                "LATEX_UNCLOSED_INLINE_VERBATIM",
                "An inline verbatim command has no closing delimiter; the rest of the line was not audited.",
                rf"\{command_name}",
            )
        )

    masked, custom_definitions, custom_names = mask_custom_caption_definitions(
        masked, path, source_map
    )
    unresolved.extend(custom_definitions)
    unresolved.extend(audit_latex_environment_balance(masked, path, source_map))

    document_end = re.search(r"\\end\s*\{document\}", masked, re.I)
    if document_end:
        document_buffer = list(masked)
        replace_range(document_buffer, document_end.start(), len(document_buffer))
        masked = "".join(document_buffer)
    body_buffer = list(masked)

    excluded_tail = latex_excluded_tail_start(masked)
    if excluded_tail is not None:
        replace_range(body_buffer, excluded_tail, len(body_buffer))

    document_begin = re.search(r"\\begin\s*\{document\}", masked, re.I)
    abstract_begin = re.search(r"\\begin\s*\{abstract\}", masked, re.I)
    if abstract_begin:
        replace_range(body_buffer, 0, abstract_begin.start())
    elif document_begin:
        replace_range(body_buffer, 0, document_begin.end())

    for match in re.finditer(
        r"\\(?:part|chapter|section|subsection|subsubsection|paragraph|subparagraph)\*?(?![A-Za-z@])",
        masked,
    ):
        replace_range(
            body_buffer,
            match.start(),
            latex_command_call_end(masked, match.start(), match.end()),
        )

    external_file = re.compile(
        r"\\(?:input|include)(?![A-Za-z@])(?:\s*\{[^{}]*\}|[ \t]+[^\s%{}]+)"
    )
    for match in external_file.finditer(masked):
        unresolved.append(
            unresolved_finding(
                path,
                source_map,
                match.start(),
                "LATEX_EXTERNAL_FILE",
                "External LaTeX files are outside the single-file Phase 1 scope.",
                match.group(0),
            )
        )
        replace_range(body_buffer, match.start(), match.end())

    for match in re.finditer(r"\\(?:captionof|subcaption|subcaptionbox)\b", masked):
        unresolved.append(
            unresolved_finding(
                path,
                source_map,
                match.start(),
                "LATEX_CUSTOM_CAPTION",
                "This caption form is not parsed deterministically in Phase 1.",
                match.group(0),
            )
        )
        replace_range(
            body_buffer,
            match.start(),
            latex_command_call_end(masked, match.start(), match.end()),
        )

    custom_caption_command = re.compile(r"\\(?P<name>[A-Za-z@]+)\b")
    for match in custom_caption_command.finditer(masked):
        command_name = match.group("name").lower()
        defined_custom = match.group("name") in custom_names
        caption_like = "caption" in command_name and command_name not in {
            "caption",
            "captionof",
            "subcaption",
            "subcaptionbox",
        }
        if command_name in LATEX_CAPTION_CONFIG_COMMANDS:
            continue
        if not defined_custom and not caption_like:
            continue
        if not defined_custom:
            unresolved.append(
                unresolved_finding(
                    path,
                    source_map,
                    match.start(),
                    "LATEX_CUSTOM_CAPTION",
                    "This caption-like command is outside the deterministic Phase 1 parser.",
                    match.group(0),
                )
            )
        replace_range(
            body_buffer,
            match.start(),
            latex_command_call_end(masked, match.start(), match.end()),
        )

    if abstract_begin:
        abstract_end = re.search(r"\\end\s*\{abstract\}", masked[abstract_begin.end() :], re.I)
        if abstract_end:
            start = abstract_begin.end()
            end = abstract_begin.end() + abstract_end.start()
            full_end = abstract_begin.end() + abstract_end.end()
            scopes.append(Scope("abstract", "abstract", masked[start:end], start))
            replace_range(body_buffer, abstract_begin.start(), full_end)
        else:
            unresolved.append(
                unresolved_finding(
                    path,
                    source_map,
                    abstract_begin.start(),
                    "LATEX_UNCLOSED_ABSTRACT",
                    "The abstract environment is not closed.",
                    r"\begin{abstract}",
                )
            )
            replace_range(body_buffer, abstract_begin.start(), len(body_buffer))

    caption_index = 0
    search_at = 0
    caption_command = re.compile(r"\\caption(?![A-Za-z@])")
    while True:
        match = caption_command.search(masked, search_at)
        if not match:
            break
        cursor = match.end()
        while cursor < len(masked) and masked[cursor].isspace():
            cursor += 1
        if cursor < len(masked) and masked[cursor] == "[":
            short_end = scan_balanced(masked, cursor, "[", "]")
            if short_end is None:
                unresolved.append(
                    unresolved_finding(
                        path,
                        source_map,
                        match.start(),
                        "LATEX_UNBALANCED_CAPTION",
                        "The optional caption argument is not balanced.",
                        r"\caption[...",
                    )
                )
                replace_range(
                    body_buffer,
                    match.start(),
                    find_line_end(masked, match.start()),
                )
                search_at = match.end()
                continue
            cursor = short_end + 1
            while cursor < len(masked) and masked[cursor].isspace():
                cursor += 1
        if cursor >= len(masked) or masked[cursor] != "{":
            unresolved.append(
                unresolved_finding(
                    path,
                    source_map,
                    match.start(),
                    "LATEX_UNSUPPORTED_CAPTION",
                    "The caption command has no standard braced argument.",
                    r"\caption",
                )
            )
            replace_range(
                body_buffer,
                match.start(),
                find_line_end(masked, match.start()),
            )
            search_at = match.end()
            continue
        close = scan_balanced(masked, cursor, "{", "}")
        if close is None:
            unresolved.append(
                unresolved_finding(
                    path,
                    source_map,
                    match.start(),
                    "LATEX_UNBALANCED_CAPTION",
                    "The caption braces are not balanced.",
                    r"\caption{...",
                )
            )
            replace_range(body_buffer, match.start(), len(body_buffer))
            search_at = match.end()
            continue
        caption_index += 1
        scopes.append(
            Scope(
                f"caption:{caption_index}",
                "caption",
                masked[cursor + 1 : close],
                cursor + 1,
            )
        )
        replace_range(body_buffer, match.start(), close + 1)
        search_at = close + 1

    scopes.append(Scope("body", "body", "".join(body_buffer), 0))
    scopes.sort(key=lambda item: (item.start_offset, item.scope_id))
    return scopes, unresolved


def acronym_key(token: str) -> str:
    return re.sub(r"[^A-Za-z0-9]", "", token).upper()


def is_acronym(token: str) -> bool:
    parts = re.split(r"[-/]", token)
    if len(parts) > 1:
        nonnumeric = [part for part in parts if part and not part.isdigit()]
        if nonnumeric and all(part.istitle() for part in nonnumeric):
            return False
        if parts[0].isdigit() and acronym_key(parts[-1]) in COMMON_EXEMPT_ACRONYMS:
            return False
        acronym_parts = [part for part in nonnumeric if is_acronym(part)]
        if len(acronym_parts) == 1 and len(nonnumeric) > 1:
            return False
    letters = [char for char in token if char.isalpha()]
    if len(letters) < 2 or sum(char.isupper() for char in letters) < 2:
        return False
    if any(char.islower() for char in letters) and not re.search(r"[A-Z]{2}", token):
        return False
    key = acronym_key(token)
    if key in COMMON_EXEMPT_ACRONYMS or re.fullmatch(r"\d+G", key):
        return False
    if re.fullmatch(r"(?:[A-Z]|S)\d{1,2}", key):
        return False
    if re.fullmatch(r"[A-Z]{2,}\d{2,}[A-Z0-9]*", key):
        return False
    if re.fullmatch(r"[A-Z]\d{3,}[A-Z0-9]*", key):
        return False
    if re.fullmatch(r"\d{4,}[A-Z]{1,3}", key):
        return False
    return True


def iter_acronym_occurrences(text: str) -> Iterable[AcronymOccurrence]:
    for match in TOKEN_RE.finditer(text):
        token = match.group(0)
        if is_acronym(token):
            yield AcronymOccurrence(token, match.start(), match.end())
            continue
        if "-" not in token and "/" not in token:
            continue
        for part in re.finditer(r"[A-Za-z0-9]+", token):
            if is_acronym(part.group(0)):
                yield AcronymOccurrence(
                    part.group(0),
                    match.start() + part.start(),
                    match.start() + part.end(),
                )


def phrase_signature(phrase: str) -> str:
    signature: list[str] = []
    for token_match in TOKEN_RE.finditer(phrase):
        token = token_match.group(0)
        parts = re.split(r"[-/]", token)
        if parts and parts[0].isdigit():
            signature.append(parts[0])
            parts = parts[1:]
            if parts and parts[0].lower() == "ary":
                parts = parts[1:]
        for part in parts:
            if part:
                signature.append(part[0])
    return "".join(signature).upper()


def is_subsequence(needle: str, haystack: str) -> bool:
    cursor = iter(haystack)
    return all(any(char == candidate for candidate in cursor) for char in needle)


def signature_matches(acronym: str, signature: str) -> bool:
    key = acronym_key(acronym)
    if key == signature:
        return True
    return len(signature) - len(key) <= 2 and is_subsequence(key, signature)


def embedded_acronym(phrase: str) -> bool:
    return any(iter_acronym_occurrences(phrase))


def expansion_before(
    text: str, paren_start: int, acronym: str
) -> tuple[str, int, int] | None:
    lower_bound = max(0, paren_start - 180)
    lookback = text[lower_bound:paren_start]
    separator = max((lookback.rfind(mark) for mark in ".;:!?()\n"), default=-1)
    segment_start = lower_bound + separator + 1
    segment = text[segment_start:paren_start]
    tokens = list(TOKEN_RE.finditer(segment))
    for size in range(1, min(8, len(tokens)) + 1):
        first = tokens[-size]
        last = tokens[-1]
        phrase = segment[first.start() : last.end()].strip()
        if not phrase or embedded_acronym(phrase):
            continue
        signature = phrase_signature(phrase)
        if signature_matches(acronym, signature):
            absolute_start = segment_start + first.start()
            absolute_end = segment_start + last.end()
            return phrase, absolute_start, absolute_end
    return None


def extend_inline_wrapper(text: str, start: int, end: int) -> tuple[int, int]:
    changed = True
    while changed:
        changed = False
        for marker in ("**", "__", "*", "_"):
            marker_start = start - len(marker)
            if marker_start < 0 or text[marker_start:start] != marker:
                continue
            closing = text.find(marker, start)
            if closing == -1 or closing > end:
                continue
            if closing == end:
                end += len(marker)
            start = marker_start
            changed = True
            break
        if changed:
            continue
        prefix_start = max(0, start - 80)
        prefix = text[prefix_start:start]
        command = re.search(r"\\[A-Za-z@]+\*?(?:\[[^\]]*\])?\{$", prefix)
        if command:
            command_start = prefix_start + command.start()
            opening = start - 1
            closing = scan_balanced(text, opening, "{", "}")
            if closing is not None and closing < end:
                start = command_start
                changed = True
            elif closing is not None and closing == end:
                start = command_start
                end = closing + 1
                changed = True
    return start, end


def plain_full_form(visible_phrase: str) -> str:
    return " ".join(match.group(0) for match in TOKEN_RE.finditer(visible_phrase))


def source_form_is_balanced(source_form: str) -> bool:
    depth = 0
    for index, char in enumerate(source_form):
        if is_escaped(source_form, index):
            continue
        if char == "{":
            depth += 1
        elif char == "}":
            depth -= 1
            if depth < 0:
                return False
    if depth != 0:
        return False
    source_form = re.sub(r"\\[*_]", "", source_form)
    for marker in ("**", "__"):
        if source_form.count(marker) % 2:
            return False
        source_form = source_form.replace(marker, "")
    return source_form.count("*") % 2 == 0 and source_form.count("_") % 2 == 0


def partial_expansion_before(text: str, paren_start: int, acronym: str) -> tuple[str, int] | None:
    lower_bound = max(0, paren_start - 160)
    lookback = text[lower_bound:paren_start]
    tokens = list(TOKEN_RE.finditer(lookback))
    key = acronym_key(acronym)
    for size in range(1, min(6, len(tokens)) + 1):
        first = tokens[-size]
        last = tokens[-1]
        phrase = lookback[first.start() : last.end()].strip()
        signature = phrase_signature(phrase)
        if signature and len(signature) < len(key) and key.endswith(signature):
            return phrase, lower_bound + first.start()
    return None


def clip_evidence(text: str, limit: int | None = 180) -> str:
    compact = re.sub(r"\s+", " ", text).strip()
    if limit is None:
        return compact
    return compact if len(compact) <= limit else compact[: limit - 3] + "..."


def make_finding(
    rule_id: str,
    check: str,
    path: str,
    source_map: SourceMap,
    offset: int,
    scope: str,
    message: str,
    evidence: str,
    *,
    span: dict[str, int] | None = None,
    replacement: str | None = None,
    evidence_limit: int | None = 180,
) -> dict[str, object]:
    line, _ = source_map.point(offset)
    result: dict[str, object] = {
        "rule_id": rule_id,
        "check": check,
        "path": path,
        "line": line,
        "scope": scope,
        "message": message,
        "evidence": clip_evidence(evidence, evidence_limit),
    }
    if span is not None:
        result["span"] = span
    if replacement is not None:
        result["replacement"] = replacement
    return result


def extract_definitions(
    scopes: Sequence[Scope],
    path: str,
    source_map: SourceMap,
) -> tuple[list[Definition], list[dict[str, object]], list[tuple[int, int]]]:
    definitions: list[Definition] = []
    partials: list[dict[str, object]] = []
    partial_ranges: list[tuple[int, int]] = []
    markdown = FORMAT_BY_SUFFIX.get(Path(path).suffix.lower()) == "markdown"
    for scope in scopes:
        masked = mask_inline_markup(scope.text, markdown=markdown)
        for match in PAREN_ACRONYM_RE.finditer(masked):
            acronym = match.group("acronym")
            if not is_acronym(acronym):
                continue
            expansion = expansion_before(masked, match.start(), acronym)
            acronym_start = scope.start_offset + match.start("acronym")
            paren_start = scope.start_offset + match.start()
            paren_end = scope.start_offset + match.end()
            if expansion:
                visible_form, local_start, local_end = expansion
                source_start, source_end = extend_inline_wrapper(
                    scope.text, local_start, local_end
                )
                full_form = plain_full_form(visible_form)
                definitions.append(
                    Definition(
                        acronym=acronym,
                        key=acronym_key(acronym),
                        full_form=full_form,
                        source_form=scope.text[source_start:source_end],
                        source_form_safe=source_form_is_balanced(
                            scope.text[source_start:source_end]
                        ),
                        normalized_full_form=re.sub(r"\s+", " ", full_form).strip().lower(),
                        scope_id=scope.scope_id,
                        full_start=scope.start_offset + source_start,
                        acronym_start=acronym_start,
                        paren_start=paren_start,
                        paren_end=paren_end,
                    )
                )
                continue
            partial = partial_expansion_before(masked, match.start(), acronym)
            if partial:
                phrase, _ = partial
                partials.append(
                    make_finding(
                        "ACR_PARTIAL_EXPANSION",
                        "acronym",
                        path,
                        source_map,
                        acronym_start,
                        scope.scope_id,
                        "The parenthetical acronym is only partially expanded.",
                        f"{phrase} ({acronym})",
                    )
                )
                partial_ranges.append((paren_start, paren_end))
    return definitions, partials, partial_ranges


def occurrence_inside(offset: int, ranges: Iterable[tuple[int, int]]) -> bool:
    return any(start <= offset < end for start, end in ranges)


def find_unbound_full_form(text: str, before: int, acronym: str) -> tuple[str, int] | None:
    start = max(0, before - 600)
    segment = text[start:before]
    tokens = list(TOKEN_RE.finditer(segment))
    target = acronym_key(acronym)
    best: tuple[str, int] | None = None
    for end_index in range(len(tokens)):
        for size in range(2, min(7, end_index + 2)):
            first = tokens[end_index - size + 1]
            last = tokens[end_index]
            phrase = segment[first.start() : last.end()]
            if embedded_acronym(phrase):
                continue
            if phrase_signature(phrase) == target:
                best = (phrase, start + first.start())
    return best


def audit_acronyms(
    text: str,
    scopes: Sequence[Scope],
    path: str,
    source_map: SourceMap,
) -> tuple[list[dict[str, object]], list[dict[str, object]], list[dict[str, object]]]:
    definitions, partials, partial_ranges = extract_definitions(scopes, path, source_map)
    safe: list[dict[str, object]] = []
    review = list(partials)
    unresolved: list[dict[str, object]] = []
    markdown = FORMAT_BY_SUFFIX.get(Path(path).suffix.lower()) == "markdown"

    forms_by_key: dict[str, dict[str, Definition]] = {}
    for definition in definitions:
        forms_by_key.setdefault(definition.key, {})[definition.normalized_full_form] = definition

    conflicting = {key for key, forms in forms_by_key.items() if len(forms) > 1}
    for key in sorted(conflicting):
        first = min(forms_by_key[key].values(), key=lambda item: item.acronym_start)
        forms = sorted(item.full_form for item in forms_by_key[key].values())
        unresolved.append(
            make_finding(
                "ACR_CONFLICTING_MAPPING",
                "acronym",
                path,
                source_map,
                first.acronym_start,
                first.scope_id,
                "The manuscript contains conflicting explicit expansions for one acronym.",
                f"{first.acronym}: " + " | ".join(forms),
            )
        )

    valid_ranges_by_scope: dict[str, list[tuple[int, int, str]]] = {}
    for definition in definitions:
        valid_ranges_by_scope.setdefault(definition.scope_id, []).append(
            (definition.paren_start, definition.paren_end, definition.key)
        )

    for scope in scopes:
        masked = mask_inline_markup(scope.text, markdown=markdown)
        occurrences: dict[str, list[tuple[AcronymOccurrence, int]]] = {}
        for occurrence in iter_acronym_occurrences(masked):
            absolute = scope.start_offset + occurrence.start
            occurrences.setdefault(acronym_key(occurrence.token), []).append(
                (occurrence, absolute)
            )

        for key, entries in sorted(occurrences.items()):
            occurrence, absolute = entries[0]
            token = occurrence.token
            valid_here = any(
                start <= absolute < end and definition_key == key
                for start, end, definition_key in valid_ranges_by_scope.get(scope.scope_id, [])
            )
            if valid_here:
                if scope.kind == "abstract" and len(entries) == 1 and key not in conflicting:
                    definition = next(
                        item
                        for item in definitions
                        if item.scope_id == scope.scope_id and item.key == key and item.paren_start <= absolute < item.paren_end
                    )
                    finding = make_finding(
                        "ACR_ABSTRACT_SINGLE_USE",
                        "acronym",
                        path,
                        source_map,
                        definition.full_start,
                        scope.scope_id,
                        "An acronym used once in the abstract can remain written in full.",
                        text[definition.full_start : definition.paren_end],
                    )
                    if definition.source_form_safe:
                        finding["span"] = source_map.span(
                            definition.full_start, definition.paren_end
                        )
                        finding["replacement"] = definition.source_form
                        safe.append(finding)
                    else:
                        finding["rule_id"] = "ACR_FORMATTED_DEFINITION_REVIEW"
                        finding["message"] = (
                            "The single-use abstract definition has nontrivial formatting; "
                            "remove the acronym only after checking the markup."
                        )
                        review.append(finding)
                continue
            if occurrence_inside(absolute, partial_ranges):
                continue
            if key in conflicting:
                continue

            forms = forms_by_key.get(key, {})
            if len(forms) == 1:
                definition = next(iter(forms.values()))
                safe.append(
                    make_finding(
                        "ACR_SCOPE_REDEFINITION",
                        "acronym",
                        path,
                        source_map,
                        absolute,
                        scope.scope_id,
                        "This independent scope uses the acronym before defining it.",
                        token,
                        span=source_map.span(absolute, absolute + len(token)),
                        replacement=f"{definition.full_form} ({token})",
                    )
                )
                continue

            unbound = find_unbound_full_form(masked, occurrence.start, token)
            if unbound:
                phrase, phrase_offset = unbound
                review.append(
                    make_finding(
                        "ACR_FULL_FORM_UNBOUND",
                        "acronym",
                        path,
                        source_map,
                        scope.start_offset + phrase_offset,
                        scope.scope_id,
                        "A likely full form appears without binding the later acronym; confirm the intended mapping.",
                        f"{phrase} ... {token}",
                    )
                )
            else:
                review.append(
                    make_finding(
                        "ACR_UNDEFINED",
                        "acronym",
                        path,
                        source_map,
                        absolute,
                        scope.scope_id,
                        "No unique explicit expansion was found for this scope.",
                        token,
                    )
                )
    return safe, review, unresolved


def audit_captions(
    scopes: Sequence[Scope], path: str, source_map: SourceMap
) -> list[dict[str, object]]:
    findings: list[dict[str, object]] = []
    for scope in scopes:
        if scope.kind not in {"caption", "table_caption"}:
            continue
        plain = re.sub(r"\\[A-Za-z@]+\*?", "", scope.text)
        words = re.findall(r"[A-Za-z0-9]+", MARK_TAG.sub("", plain))
        if len(words) < 8:
            findings.append(
                make_finding(
                    "CAPTION_TOO_SHORT",
                    "caption",
                    path,
                    source_map,
                    scope.start_offset,
                    scope.scope_id,
                    "The caption is too short to establish a self-contained reading.",
                    scope.text,
                )
            )
        panels = list(re.finditer(r"\([a-z]\)", plain, re.I))
        if len(panels) >= 2 and len(words) < 18:
            findings.append(
                make_finding(
                    "CAPTION_PANEL_UNEXPLAINED",
                    "caption",
                    path,
                    source_map,
                    scope.start_offset + panels[0].start(),
                    scope.scope_id,
                    "Multiple panel labels appear without enough text to explain each panel.",
                    scope.text,
                )
            )
        statistical = re.search(r"\b(?:whiskers?|error bars?|shaded (?:area|region)|boxes?)\b", plain, re.I)
        definition_cue = re.search(
            r"\b(?:denote|denotes|indicate|indicates|represent|represents|correspond|percentile|median|minimum|maximum|standard deviation|confidence|interquartile|IQR)\b",
            plain,
            re.I,
        )
        if statistical and not definition_cue:
            findings.append(
                make_finding(
                    "CAPTION_STATISTIC_UNDEFINED",
                    "caption",
                    path,
                    source_map,
                    scope.start_offset + statistical.start(),
                    scope.scope_id,
                    "A statistical encoding is named without defining what it represents.",
                    statistical.group(0),
                )
            )
    return findings


def audit_language_boundaries(
    scopes: Sequence[Scope], path: str, source_map: SourceMap
) -> tuple[list[dict[str, object]], list[dict[str, object]]]:
    review: list[dict[str, object]] = []
    protected: list[dict[str, object]] = []
    markdown = FORMAT_BY_SUFFIX.get(Path(path).suffix.lower()) == "markdown"
    for scope in scopes:
        if scope.kind not in {"abstract", "body", "caption", "table_caption"}:
            continue
        masked = mask_inline_markup(scope.text, markdown=markdown)
        if scope.kind in {"abstract", "body"}:
            for pattern in DEFENSIVE_PATTERNS:
                for match in pattern.finditer(masked):
                    review.append(
                        make_finding(
                            "LANG_DEFENSIVE_OR_META",
                            "defensive_language",
                            path,
                            source_map,
                            scope.start_offset + match.start(),
                            scope.scope_id,
                            "Rewrite this defensive or meta-discourse phrase as a direct factual statement.",
                            match.group(0),
                        )
                    )
        for pattern in PROTECTED_PATTERNS:
            for match in pattern.finditer(masked):
                protected.append(
                    make_finding(
                        "LANG_SCIENTIFIC_QUALIFIER",
                        "defensive_language",
                        path,
                        source_map,
                        scope.start_offset + match.start(),
                        scope.scope_id,
                        "Preserve this scientific boundary unless the underlying evidence changes.",
                        match.group(0),
                    )
                )
    return review, protected


def mask_markdown_tables(text: str) -> str:
    """Mask pipe tables without changing offsets or line structure."""

    buffer = list(text)
    lines: list[tuple[int, int, str]] = []
    offset = 0
    for line in text.splitlines(keepends=True):
        lines.append((offset, offset + len(line), line))
        offset += len(line)

    delimiter = re.compile(
        r"^\s*\|?\s*:?-{3,}:?\s*(?:\|\s*:?-{3,}:?\s*)+\|?\s*$"
    )
    masked_lines: set[int] = set()
    for index, (_, _, line) in enumerate(lines):
        content = line.rstrip("\r\n")
        if not delimiter.fullmatch(content):
            continue
        masked_lines.add(index)
        if index > 0 and "|" in lines[index - 1][2]:
            masked_lines.add(index - 1)
        following = index + 1
        while following < len(lines):
            row = lines[following][2].rstrip("\r\n")
            if not row.strip() or "|" not in row:
                break
            masked_lines.add(following)
            following += 1

    for index, (_, _, line) in enumerate(lines):
        if re.match(r"^\s*\|.*\|\s*(?:\r?\n)?$", line):
            masked_lines.add(index)

    for index in masked_lines:
        start, end, _ = lines[index]
        replace_range(buffer, start, end)
    return "".join(buffer)


def mask_latex_table_environments(text: str) -> str:
    """Mask table bodies while leaving separately parsed captions available."""

    table_environments = {
        "array",
        "longtable",
        "longtblr",
        "table",
        "table*",
        "sidewaystable",
        "sidewaystable*",
        "supertabular",
        "tabu",
        "tabular",
        "tabular*",
        "tabularx",
        "tblr",
    }

    def is_table_environment(name: str) -> bool:
        normalized = name.lower()
        return (
            normalized in table_environments
            or "table" in normalized
            or "tabular" in normalized
        )

    buffer = list(text)
    stack: list[tuple[str, int]] = []
    command = re.compile(r"\\(?P<kind>begin|end)\s*\{(?P<name>[A-Za-z@]+\*?)\}")
    for match in command.finditer(text):
        name = match.group("name").lower()
        if not is_table_environment(name):
            continue
        if match.group("kind") == "begin":
            stack.append((name, match.start()))
            continue
        matching_index = next(
            (index for index in range(len(stack) - 1, -1, -1) if stack[index][0] == name),
            None,
        )
        if matching_index is None:
            continue
        start = stack[matching_index][1]
        replace_range(buffer, start, match.end())
        del stack[matching_index:]
    for _, start in stack:
        replace_range(buffer, start, len(buffer))
    return "".join(buffer)


def mask_latex_structure_commands(text: str) -> str:
    return mask_matches(
        text,
        (re.compile(r"\\(?:begin|end)\s*\{[^{}]*\}"),),
    )


def markdown_list_item_ranges(text: str) -> list[tuple[int, int, int]]:
    lines: list[tuple[int, int, str]] = []
    offset = 0
    for line in text.splitlines(keepends=True):
        lines.append((offset, offset + len(line), line))
        offset += len(line)
    marker = re.compile(r"^ {0,3}(?:[-+*]|\d+[.)])\s+")
    ranges: list[tuple[int, int, int]] = []
    for index, (start, end, line) in enumerate(lines):
        match = marker.match(line)
        if not match:
            continue
        item_end = end
        following = index + 1
        while following < len(lines):
            _, continuation_end, continuation = lines[following]
            if not continuation.strip() or marker.match(continuation):
                break
            if re.match(
                r"^ {0,3}(?:#{1,6}\s+|>|```|~~~|<\s*/?(?:table|pre|code|h[1-6])\b)",
                continuation,
                re.I,
            ):
                break
            item_end = continuation_end
            following += 1
        ranges.append((start, item_end, start + match.end()))
    return ranges


def latex_list_item_ranges(text: str) -> list[tuple[int, int, int]]:
    markers = list(
        re.finditer(r"\\item(?![A-Za-z@])(?:\s*\[[^\]\n]*\])?\s*", text)
    )
    environment_end = re.compile(r"\\end\s*\{(?:itemize|enumerate|description)\}")
    ranges: list[tuple[int, int, int]] = []
    for index, marker in enumerate(markers):
        candidates = [len(text)]
        if index + 1 < len(markers):
            candidates.append(markers[index + 1].start())
        closing = environment_end.search(text, marker.end())
        if closing:
            candidates.append(closing.start())
        ranges.append((marker.start(), min(candidates), marker.end()))
    return ranges


def protect_sentence_periods(text: str, *, caption: bool) -> str:
    buffer = list(text)
    for match in NO_NUMBER_RE.finditer(text):
        buffer[match.start("period")] = " "
    for match in re.finditer(r"(?<=\d)\.(?=\d)", text):
        buffer[match.start()] = " "
    if caption:
        prefix = re.match(
            r"\s*(?:(?:fig(?:ure)?\.?|table)\s+"
            r"[A-Z0-9]+(?:\s*\([A-Za-z0-9]+\))*\s*[.:])",
            text,
            re.I,
        )
        if prefix:
            for index in range(prefix.start(), prefix.end()):
                if buffer[index] in ".?!":
                    buffer[index] = " "
    return "".join(buffer)


def append_sentence_units(
    units: list[SentenceUnit],
    scope: Scope,
    source_text: str,
    visible: str,
    start: int,
    end: int,
    *,
    allow_unterminated: bool,
) -> None:
    if end <= start:
        return
    segment = visible[start:end]
    segmentation = protect_sentence_periods(
        segment,
        caption=scope.kind in {"caption", "table_caption"},
    )

    def add(local_start: int, local_end: int) -> None:
        candidate = visible[start + local_start : start + local_end]
        first = re.search(r"\S", candidate)
        if not first:
            return
        trailing = re.search(r"\S(?=\s*$)", candidate)
        if not trailing:
            return
        unit_start = start + local_start + first.start()
        unit_end = start + local_start + trailing.end()
        unit_visible = visible[unit_start:unit_end]
        if not re.search(r"[A-Za-z]", unit_visible):
            return
        absolute_start = scope.start_offset + unit_start
        absolute_end = scope.start_offset + unit_end
        units.append(
            SentenceUnit(
                scope.scope_id,
                absolute_start,
                absolute_end,
                source_text[absolute_start:absolute_end],
                unit_visible,
            )
        )

    matches = list(NEGATION_SENTENCE_RE.finditer(segmentation))
    for match in matches:
        add(match.start(), match.end())
    if allow_unterminated:
        trailing_start = matches[-1].end() if matches else 0
        if re.search(r"[A-Za-z]", segmentation[trailing_start:]):
            add(trailing_start, len(segment))


def extract_negation_sentence_units(
    scopes: Sequence[Scope], source_text: str, *, markdown: bool
) -> list[SentenceUnit]:
    units: list[SentenceUnit] = []
    for scope in scopes:
        if scope.kind not in {"abstract", "body", "caption", "table_caption"}:
            continue
        if markdown:
            visible = mask_markdown_tables(
                mask_markdown_raw_html(
                    mask_inline_markup(scope.text, markdown=True)
                )[0]
            )
        else:
            visible = mask_latex_table_environments(scope.text)
            visible = mask_latex_structure_commands(visible)
            visible = mask_inline_markup(visible, markdown=False)

        if scope.kind in {"caption", "table_caption"}:
            append_sentence_units(
                units,
                scope,
                source_text,
                visible,
                0,
                len(visible),
                allow_unterminated=True,
            )
            continue

        item_ranges = (
            markdown_list_item_ranges(visible)
            if markdown
            else latex_list_item_ranges(scope.text)
        )
        prose_buffer = list(visible)
        for item_start, item_end, content_start in item_ranges:
            append_sentence_units(
                units,
                scope,
                source_text,
                visible,
                content_start,
                item_end,
                allow_unterminated=True,
            )
            replace_range(prose_buffer, item_start, item_end)

        prose = "".join(prose_buffer)
        for paragraph in re.finditer(
            r"(?:^|\n\s*\n)(?P<body>.*?)(?=\n\s*\n|$)", prose, re.S
        ):
            body = paragraph.group("body")
            if not body.strip():
                continue
            start = paragraph.start("body")
            append_sentence_units(
                units,
                scope,
                source_text,
                prose,
                start,
                start + len(body),
                allow_unterminated=False,
            )
    return sorted(units, key=lambda item: (item.start, item.end, item.scope_id))


def range_is_occupied(occupied: Sequence[bool], start: int, end: int) -> bool:
    return any(occupied[start:end])


def occupy_range(occupied: list[bool], start: int, end: int) -> None:
    for index in range(max(0, start), min(end, len(occupied))):
        occupied[index] = True


def find_negative_hits(text: str) -> list[NegativeHit]:
    occupied = [False] * len(text)
    hits: list[NegativeHit] = []

    for match in NO_NUMBER_RE.finditer(text):
        occupy_range(occupied, match.start(), match.end())

    paired_not = re.compile(r"\bnot\b(?=\s+only\b)", re.I)
    for match in paired_not.finditer(text):
        if re.search(
            r"\bbut\b.*?\balso\b",
            text[match.end() :],
            re.I | re.S,
        ):
            occupy_range(occupied, match.start(), match.end())

    pending_neither: list[re.Match[str]] = []
    for token in re.finditer(r"\b(?:neither|nor)\b", text, re.I):
        if token.group(0).lower() == "neither":
            pending_neither.append(token)
            continue
        if not pending_neither:
            continue
        pending_neither_match = pending_neither.pop()
        if not range_is_occupied(
            occupied, pending_neither_match.start(), pending_neither_match.end()
        ) and not range_is_occupied(occupied, token.start(), token.end()):
            occupy_range(
                occupied,
                pending_neither_match.start(),
                pending_neither_match.end(),
            )
            occupy_range(occupied, token.start(), token.end())
            hits.append(
                NegativeHit(
                    pending_neither_match.start(),
                    token.end(),
                    f"{pending_neither_match.group(0)} ... {token.group(0)}",
                    "coordination",
                )
            )

    def collect(patterns: Sequence[re.Pattern[str]], category: str) -> None:
        for pattern in patterns:
            for match in pattern.finditer(text):
                if range_is_occupied(occupied, match.start(), match.end()):
                    continue
                occupy_range(occupied, match.start(), match.end())
                hits.append(
                    NegativeHit(
                        match.start(),
                        match.end(),
                        clip_evidence(match.group(0), None),
                        category,
                    )
                )

    collect(FIXED_INDIRECT_PATTERNS, "fixed_indirect")
    collect(NEGATIVE_AUXILIARY_PATTERNS, "atomic")

    for match in FAIL_TO_PATTERN.finditer(text):
        fail_start, fail_end = match.span("fail")
        to_start, to_end = match.span("to")
        if range_is_occupied(occupied, fail_start, fail_end) or range_is_occupied(
            occupied, to_start, to_end
        ):
            continue
        occupy_range(occupied, fail_start, fail_end)
        occupy_range(occupied, to_start, to_end)
        hits.append(
            NegativeHit(
                fail_start,
                to_end,
                f"{match.group('fail')} ... {match.group('to')}",
                "atomic",
            )
        )

    collect(ATOMIC_NEGATIVE_PATTERNS, "atomic")
    return sorted(hits, key=lambda item: (item.start, item.end, item.category))


def audit_negation_chains(
    scopes: Sequence[Scope], text: str, path: str, source_map: SourceMap
) -> list[dict[str, object]]:
    markdown = FORMAT_BY_SUFFIX.get(Path(path).suffix.lower()) == "markdown"
    units = extract_negation_sentence_units(scopes, text, markdown=markdown)
    findings: list[dict[str, object]] = []
    for unit in units:
        hits = find_negative_hits(unit.visible_text)
        if not hits:
            continue
        fixed_indirect = any(hit.category == "fixed_indirect" for hit in hits)
        if not fixed_indirect and len(hits) < 2:
            continue
        normalized_sentence = clip_evidence(unit.source_text, None)
        hit_evidence = "; ".join(
            f'"{clip_evidence(hit.text, None)}" [{hit.category}]' for hit in hits
        )
        findings.append(
            make_finding(
                "LANG_NEGATION_CHAIN",
                "negative_construction",
                path,
                source_map,
                unit.start + hits[0].start,
                unit.scope_id,
                "Review this indirect or repeated negative construction; do not rewrite it automatically.",
                f"Sentence: {normalized_sentence} | Hits: {hit_evidence}",
                evidence_limit=None,
            )
        )
    return findings


def sentence_words(text: str) -> tuple[str, ...]:
    return tuple(re.findall(r"[A-Za-z0-9]+", MARK_TAG.sub("", text).lower()))


def extract_sentences(
    scopes: Sequence[Scope], source_text: str, *, markdown: bool
) -> list[Sentence]:
    sentences: list[Sentence] = []
    paragraph_id = 0
    for scope in scopes:
        if scope.kind not in {"abstract", "body"}:
            continue
        masked = mask_inline_markup(scope.text, markdown=markdown)
        for paragraph in re.finditer(r"(?:^|\n\s*\n)(?P<body>.*?)(?=\n\s*\n|$)", masked, re.S):
            body = paragraph.group("body")
            body_start = paragraph.start("body")
            if not body.strip() or re.match(r"\s*(?:[-*+] |\|)", body):
                paragraph_id += 1
                continue
            for match in SENTENCE_RE.finditer(body):
                start = scope.start_offset + body_start + match.start()
                end = scope.start_offset + body_start + match.end()
                original = source_text[start:end].strip()
                words = sentence_words(original)
                if len(words) < 6:
                    continue
                sentences.append(Sentence(scope.scope_id, paragraph_id, start, end, original, words))
            paragraph_id += 1
    return sorted(sentences, key=lambda item: (item.start, item.end, item.scope_id))


def jaccard(left: Sequence[str], right: Sequence[str]) -> float:
    left_set, right_set = set(left), set(right)
    union = left_set | right_set
    return 0.0 if not union else len(left_set & right_set) / len(union)


def audit_repetition(
    scopes: Sequence[Scope], text: str, path: str, source_map: SourceMap
) -> tuple[list[dict[str, object]], list[dict[str, object]]]:
    safe: list[dict[str, object]] = []
    review: list[dict[str, object]] = []
    markdown = FORMAT_BY_SUFFIX.get(Path(path).suffix.lower()) == "markdown"
    sentences = extract_sentences(scopes, text, markdown=markdown)
    safe_pairs: set[tuple[int, int]] = set()
    safe_duplicate_starts: set[int] = set()

    for left, right in zip(sentences, sentences[1:]):
        if (
            left.scope_id != "body"
            or right.scope_id != "body"
            or left.paragraph != right.paragraph
            or left.text != right.text
        ):
            continue
        safe_pairs.add((left.start, right.start))
        safe_duplicate_starts.add(right.start)
        safe.append(
            make_finding(
                "REPETITION_ADJACENT_EXACT",
                "repetition",
                path,
                source_map,
                right.start,
                right.scope_id,
                "This sentence exactly duplicates the immediately preceding sentence.",
                right.text,
                span=source_map.span(left.end, right.end),
                replacement="",
            )
        )

    candidate_count = 0
    for right_index, right in enumerate(sentences):
        if candidate_count >= 50:
            break
        if right.start in safe_duplicate_starts:
            continue
        for left in sentences[:right_index]:
            if left.start in safe_duplicate_starts:
                continue
            if (left.start, right.start) in safe_pairs:
                continue
            if len(set(left.words) | set(right.words)) < 8:
                continue
            score = jaccard(left.words, right.words)
            if score < 0.85:
                continue
            review.append(
                make_finding(
                    "REPETITION_POTENTIAL_CLUSTER",
                    "repetition",
                    path,
                    source_map,
                    right.start,
                    right.scope_id,
                    "These non-adjacent sentences may repeat the same function; review before compressing.",
                    f"line {source_map.point(left.start)[0]}: {left.text} || line {source_map.point(right.start)[0]}: {right.text}",
                )
            )
            candidate_count += 1
            break
    return safe, review


def stable_sort(findings: list[dict[str, object]]) -> list[dict[str, object]]:
    return sorted(
        findings,
        key=lambda item: (
            str(item.get("path", "")).lower(),
            int(item.get("line", 0)),
            str(item.get("rule_id", "")),
            str(item.get("scope", "")),
        ),
    )


def audit_supported_language(
    scopes: Sequence[Scope], path: str, source_map: SourceMap
) -> list[dict[str, object]]:
    for scope in scopes:
        match = re.search(r"[\u3400-\u4dbf\u4e00-\u9fff]", scope.text)
        if match:
            return [
                unresolved_finding(
                    path,
                    source_map,
                    scope.start_offset + match.start(),
                    "INPUT_NON_ENGLISH_TEXT",
                    "Convention audit v1 supports English manuscripts only; non-English visible text requires manual review.",
                    match.group(0),
                    scope.scope_id,
                )
            ]
    return []


def empty_categories() -> dict[str, list[dict[str, object]]]:
    return {name: [] for name in CATEGORY_NAMES}


def parse_error_report(path: Path, code: str, message: str, line: int | None = None) -> dict[str, object]:
    categories = empty_categories()
    error: dict[str, object] = {"code": code, "message": message}
    if line is not None:
        error["line"] = line
    suffix = path.suffix.lower()
    return {
        "schema_version": SCHEMA_VERSION,
        "status": "parse_error",
        "input": {"path": str(path.resolve()), "sha256": None, "format": FORMAT_BY_SUFFIX.get(suffix)},
        "scopes": [],
        **categories,
        "counts": {**{name: 0 for name in CATEGORY_NAMES}, "total": 0},
        "error": error,
    }


def audit_path(path: Path) -> dict[str, object]:
    suffix = path.suffix.lower()
    if suffix not in FORMAT_BY_SUFFIX:
        return parse_error_report(path, "unsupported_format", "Only Markdown and LaTeX inputs are supported.")
    try:
        payload = path.read_bytes()
    except OSError as exc:
        return parse_error_report(path, "input_unreadable", str(exc))
    try:
        text = payload.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        line = payload[: exc.start].count(b"\n") + 1
        return parse_error_report(path, "invalid_utf8", str(exc), line)
    if not text.strip():
        return parse_error_report(path, "empty_input", "The manuscript is empty.")

    resolved_path = str(path.resolve())
    source_map = SourceMap(text)
    format_name = FORMAT_BY_SUFFIX[suffix]
    try:
        if format_name == "markdown":
            scopes, parser_unresolved = parse_markdown(text, source_map, resolved_path)
        else:
            scopes, parser_unresolved = parse_latex(text, source_map, resolved_path)
    except (IndexError, ValueError) as exc:
        return parse_error_report(path, "structure_parse_failed", str(exc))
    parser_unresolved.extend(audit_supported_language(scopes, resolved_path, source_map))

    safe_acronyms, review_acronyms, unresolved_acronyms = audit_acronyms(
        text, scopes, resolved_path, source_map
    )
    caption_findings = audit_captions(scopes, resolved_path, source_map)
    defensive_findings, protected = audit_language_boundaries(scopes, resolved_path, source_map)
    negation_findings = audit_negation_chains(scopes, text, resolved_path, source_map)
    safe_repetition, review_repetition = audit_repetition(scopes, text, resolved_path, source_map)

    categories = {
        "safe_findings": stable_sort(safe_acronyms + safe_repetition),
        "review_candidates": stable_sort(
            review_acronyms
            + caption_findings
            + defensive_findings
            + negation_findings
            + review_repetition
        ),
        "protected_qualifiers": stable_sort(protected),
        "unresolved": stable_sort(parser_unresolved + unresolved_acronyms),
    }
    counts = {name: len(categories[name]) for name in CATEGORY_NAMES}
    counts["total"] = sum(counts.values())
    return {
        "schema_version": SCHEMA_VERSION,
        "status": "clean" if counts["total"] == 0 else "has_findings",
        "input": {"path": resolved_path, "sha256": sha256_bytes(payload), "format": format_name},
        "scopes": [
            {
                "id": scope.scope_id,
                "kind": scope.kind,
                "start_line": source_map.point(scope.start_offset)[0],
            }
            for scope in scopes
        ],
        **categories,
        "counts": counts,
        "error": None,
    }


STRICT_TOKEN_RE = re.compile(r"(?<![A-Za-z0-9])[A-Za-z0-9]+(?:-[A-Za-z0-9]+)*(?![A-Za-z0-9])")
STRICT_PAREN_RE = re.compile(r"[（(](?P<inside>[^()（）\n]{1,180})[）)]")
STRICT_NUMBERED_RANGE_RE = re.compile(
    r"(?<![A-Za-z0-9-])(?P<prefix>[A-Za-z]+)(?P<first>[0-9]+)"
    r"[ \t]*[-–][ \t]*(?P=prefix)(?P<last>[0-9]+)(?![A-Za-z0-9-])"
)
STRICT_STANDARD_RE = re.compile(
    r"(?<![A-Za-z0-9])(?:IEEE|ITU-R|ITU-T|3GPP|ETSI|ISO|IEC|RFC|GB/T)\s+"
    r"(?:(?:Std\.?|TR|TS|EN|Rec\.?)\s+)?(?:[A-Z]{1,3}\.?\s*)?"
    r"[0-9]+(?:[.-][0-9A-Za-z]+)*(?![A-Za-z0-9])"
)
STRICT_MODULATION_RE = re.compile(
    r"(?<![A-Za-z0-9])\d{1,4}-(?:QAM|PSK|APSK|PAM|FSK|ASK)(?![A-Za-z0-9])"
)
STRICT_MODEL_CONTEXT = re.compile(
    r"(?i)(?:Keysight|Ceyear|Rohde\s*&\s*Schwarz|AWG|VNA|amplifier|mixer|"
    r"synthesizer|oscilloscope|示波器|功放|混频器|放大器|信号源|倍频器)"
)
STRICT_NON_MODEL_ID_CONTEXT = re.compile(
    r"(?i)(?:\b(?:grants?|funding|funded|awards?|contracts?)\b|"
    r"\bproject\s+(?:no\.?|number|id)\b|资助|基金|项目编号|合同编号)"
)
STRICT_COMPOUND_SUFFIXES = {
    "based", "assisted", "aided", "enabled", "driven", "free", "like",
    "level", "band", "domain", "mode", "type", "only",
}
STRICT_UNITS = (
    r"[munpkMGT]?Hz", r"dB(?:m|i|c|r|W)?", r"[kMG]?Baud",
    r"[kMG]?Sa/s", r"[kMG]?bit/s", r"[kMG]?bps", r"[KMGTPE]iB", r"[kMG]?B",
    r"[munpkM]?W", r"[munpkM]?V", r"[munpkM]?A", r"[munpkM]?s",
    r"[munpk]?m", r"hPa", r"Pa", r"K", r"rad", r"sr", r"ppm", r"ppb",
)
STRICT_UNIT_RE = re.compile(
    r"(?<![A-Za-z0-9])(?:" + "|".join(STRICT_UNITS) + r")(?![A-Za-z0-9])"
)
STRICT_BASE_EXEMPT = {
    "IEEE", "DOI", "URL", "PDF", "ASCII", "UTF", "JSON", "XML", "HTML",
    "ORCID", "SI", "ITU-R", "ITU-T", "3GPP", "ETSI", "ISO", "IEC", "RFC", "GB/T",
}
STRICT_ROMAN = {"I", "II", "III", "IV", "V", "VI", "VII", "VIII", "IX", "X", "XI", "XII", "XIII", "XIV", "XV", "XVI", "XVII", "XVIII", "XIX", "XX"}
STRICT_ROMAN_CONTEXT = re.compile(
    r"(?i)(?:Section|Sec\.|Part|Table|Fig\.|Figure|Chapter|Appendix|Phase|Stage|Type|Class|No\.|第)\s*$"
)
STRICT_MACRO_COMMANDS = {
    "ac": "first", "acp": "first", "gls": "first", "glspl": "first",
    "acl": "long", "glsentrylong": "long", "acf": "first_once", "glsfirst": "first_once",
    "acs": "short", "glsentryshort": "short",
}


@dataclass(frozen=True)
class StrictDocument:
    path: Path
    text: str
    payload: bytes
    source_map: SourceMap
    scopes: tuple[Scope, ...]
    parser_unresolved: tuple[dict[str, object], ...]


@dataclass(frozen=True)
class StrictUnit:
    scope_id: str
    kind: str
    text: str
    start_offset: int
    document: StrictDocument


@dataclass(frozen=True)
class StrictOccurrence:
    token: str
    start: int
    end: int
    kind: str = "text"
    macro_key: str | None = None


@dataclass(frozen=True)
class LatexInclude:
    start: int
    end: int
    evidence: str
    target: Path


def normalize_expansion(value: str) -> str:
    value = value.replace("–", "-").replace("—", "-").replace("−", "-")
    value = re.sub(r"\\(?:text|mathrm|textrm|emph|mbox)\s*\{([^{}]*)\}", r"\1", value)
    value = re.sub(r"[{}*_`$]", "", value)
    value = re.sub(r"\s+", " ", value).strip().casefold()
    return value


def mask_strict_units(text: str) -> str:
    masked = mask_matches(text, (STRICT_STANDARD_RE, STRICT_MODULATION_RE, STRICT_UNIT_RE))
    masked = mask_matches(masked, (re.compile(r"(?<![A-Za-z0-9])(?:O2|H2O|CO2|N2|O3)(?![A-Za-z0-9])"),))
    masked = mask_matches(masked, (re.compile(r"(?<![A-Za-z0-9])S[1-4][1-4](?![A-Za-z0-9])"),))
    return masked


def strict_range_members(numbered: re.Match[str], aliases: set[str]) -> tuple[str, ...]:
    """Expand an ascending range up to and including the first unlisted member."""
    prefix, first, last = numbered.group("prefix", "first", "last")
    if numbered.group() in aliases or len(numbered.group()) > 180:
        return ()
    if prefix + first not in aliases and prefix + last not in aliases and sum(c.isupper() for c in prefix) < 2:
        return ()
    start, stop = int(first), int(last)
    width = len(first) if first.startswith("0") else 0
    if start >= stop or str(stop).zfill(width) != last:
        return ()
    members = []
    for index in range(start, stop + 1):
        token = prefix + str(index).zfill(width)
        members.append(token)
        if token not in aliases:
            break
    return tuple(members)


def strict_candidate_occurrences(
    text: str,
    aliases: set[str],
) -> list[StrictOccurrence]:
    visible = mask_strict_units(text)
    candidates: list[StrictOccurrence] = []
    buffer = list(visible)
    for numbered in STRICT_NUMBERED_RANGE_RE.finditer(visible):
        members = strict_range_members(numbered, aliases)
        if members:
            candidates.extend(StrictOccurrence(token, *numbered.span()) for token in members)
            replace_range(buffer, *numbered.span())
    visible = "".join(buffer)
    for match in STRICT_TOKEN_RE.finditer(visible):
        token = match.group(0)
        if re.fullmatch(r"([A-Z])\d+-\1\d+", token):
            continue
        pieces = token.split("-")
        if len(pieces) > 1 and pieces[-1].casefold() in STRICT_COMPOUND_SUFFIXES:
            prefix_end = match.start() + len("-".join(pieces[:-1]))
            prefix = "-".join(pieces[:-1])
            if prefix in aliases or sum(char.isupper() for char in prefix) >= 2:
                candidates.append(StrictOccurrence(prefix, match.start(), prefix_end))
            continue
        if len(pieces) > 1:
            acronym_parts = [
                (index, piece)
                for index, piece in enumerate(pieces)
                if piece in aliases or sum(char.isupper() for char in piece) >= 2
            ]
            if len(acronym_parts) == 1:
                part_index, part = acronym_parts[0]
                other_parts = [
                    piece
                    for index, piece in enumerate(pieces)
                    if index != part_index
                ]
                if all(re.fullmatch(r"[a-z]+", piece) for piece in other_parts):
                    start = match.start() + sum(
                        len(piece) + 1 for piece in pieces[:part_index]
                    )
                    candidates.append(StrictOccurrence(part, start, start + len(part)))
                    continue
        if token in STRICT_BASE_EXEMPT:
            continue
        if token in aliases or sum(char.isupper() for char in token) >= 2:
            if re.search(r"\d{3,}", token):
                prefix = re.split(r"[.!?。！？\n]", visible[: match.start()])[-1]
                suffix = re.split(r"[.!?。！？\n]", visible[match.end() :])[0]
                context = " ".join(prefix.split()[-3:] + suffix.split()[:3])
                if STRICT_NON_MODEL_ID_CONTEXT.search(context):
                    continue
                if STRICT_MODEL_CONTEXT.search(context) or token in aliases:
                    continue
                candidates.append(StrictOccurrence(token, match.start(), match.end(), "model_review"))
                continue
            if token in STRICT_ROMAN:
                prefix = visible[max(0, match.start() - 24) : match.start()]
                if STRICT_ROMAN_CONTEXT.search(prefix):
                    continue
            candidates.append(StrictOccurrence(token, match.start(), match.end()))
    return candidates


def strict_parenthetical_abbreviations(
    text: str, aliases: set[str]
) -> Iterable[tuple[re.Match[str], StrictOccurrence, re.Match[str] | None]]:
    for parenthetical in STRICT_PAREN_RE.finditer(text):
        inside = parenthetical.group("inside")
        numbered = STRICT_NUMBERED_RANGE_RE.fullmatch(inside.strip())
        if numbered and numbered.group() not in aliases:
            start = parenthetical.start("inside") + len(inside) - len(inside.lstrip())
            end = start + len(numbered.group())
            token = numbered["prefix"] + numbered["first"]
            yield parenthetical, StrictOccurrence(token, start, end, "range"), numbered
            continue
        token_matches = [
            match for match in STRICT_TOKEN_RE.finditer(inside)
            if match.group(0) in aliases or sum(char.isupper() for char in match.group(0)) >= 2
        ]
        if not token_matches:
            continue
        token_match = token_matches[-1]
        token = token_match.group(0)
        start = parenthetical.start("inside") + token_match.start()
        end = parenthetical.start("inside") + token_match.end()
        yield parenthetical, StrictOccurrence(token, start, end, "definition"), None


def strict_expansion_candidates(
    text: str, parenthetical: re.Match[str], occurrence: StrictOccurrence
) -> list[str]:
    inside = parenthetical.group("inside")
    local_start = occurrence.start - parenthetical.start("inside")
    inside_prefix = inside[:local_start].strip(" \t,，;；:：")
    candidates: list[str] = []
    if inside_prefix:
        candidates.append(inside_prefix)
    before = text[: parenthetical.start()]
    boundary = max(before.rfind(mark) for mark in ".;:!?。！？\n") + 1
    trailing = before[boundary:].strip(" \t,，;；:：")
    if trailing:
        candidates.append(trailing)
    return candidates


def strict_range_label(label: str, numbered: re.Match[str]) -> str:
    """A table label can cover a wider interval than the one being defined."""
    bounds = re.search(r"(?<![0-9])([0-9]{1,180})\s*-\s*([0-9]{1,180})$", label)
    if not bounds:
        return label
    if int(bounds[1]) <= int(numbered["first"]) and int(numbered["last"]) <= int(bounds[2]):
        return label[: bounds.start()].rstrip()
    return ""


def strict_match_expansion(
    candidates: Sequence[str],
    entry: terminology_table.TermEntry,
    numbered: re.Match[str] | None = None,
) -> tuple[bool, bool, str]:
    """Return (matched, ambiguous_chinese, normalized_observed_form)."""
    normalized_english = terminology_table.normalized_english(
        normalize_expansion(entry.english)
    )
    normalized_chinese = re.sub(r"\s+", "", entry.chinese)
    for candidate in candidates:
        normalized = normalize_expansion(candidate)
        if numbered:
            suffix = rf"(?<![0-9]){numbered['first']}\s*-\s*{numbered['last']}$"
            phrase = re.sub(suffix, "", normalized).rstrip()
            english = strict_range_label(normalized_english, numbered)
            chinese = strict_range_label(normalize_expansion(entry.chinese), numbered)
            if english and re.search(r"(?<![a-z0-9])" + re.escape(english) + r"s?$", phrase):
                return True, False, normalized_english
            if chinese and re.sub(r"\s+", "", phrase).endswith(re.sub(r"\s+", "", chinese)):
                return True, False, normalized_english
            return False, bool(re.search(r"[\u3400-\u9fff]", candidate)), normalized
        if normalized and normalized.endswith(normalized_english):
            return True, False, normalized_english
        if normalized_chinese and re.sub(r"\s+", "", candidate).endswith(normalized_chinese):
            return True, False, normalized_english
        for other in (entry.english, entry.chinese):
            if other and normalized.endswith(normalize_expansion(other)):
                return True, False, normalized_english
        if re.search(r"[\u3400-\u9fff]", candidate):
            return False, True, normalized
        english_words = re.findall(r"[A-Za-z0-9]+(?:[-/][A-Za-z0-9]+)*", candidate)
        if len(english_words) >= 2:
            return False, False, normalized
    return False, False, ""


def parse_latex_acronym_declarations(
    text: str,
) -> tuple[dict[str, tuple[str, str]], list[tuple[int, int]], list[tuple[int, str]]]:
    declarations: dict[str, tuple[str, str]] = {}
    ranges: list[tuple[int, int]] = []
    unresolved: list[tuple[int, str]] = []

    def read_group(source: str, start: int, opening: str, closing: str) -> tuple[str, int] | None:
        if start >= len(source) or source[start] != opening:
            return None
        depth = 1
        cursor = start + 1
        while cursor < len(source):
            if source[cursor] == opening and not is_escaped(source, cursor):
                depth += 1
            elif source[cursor] == closing and not is_escaped(source, cursor):
                depth -= 1
                if depth == 0:
                    return source[start + 1 : cursor], cursor + 1
            cursor += 1
        return None

    command = re.compile(r"\\(?P<name>newacronym|DeclareAcronym)(?![A-Za-z@])")
    for match in command.finditer(text):
        cursor = match.end()
        while cursor < len(text) and text[cursor].isspace():
            cursor += 1
        if match.group("name") == "newacronym":
            if cursor < len(text) and text[cursor] == "[":
                option = read_group(text, cursor, "[", "]")
                if option is None:
                    unresolved.append((match.start(), r"unclosed optional \newacronym options"))
                    continue
                cursor = option[1]
                while cursor < len(text) and text[cursor].isspace():
                    cursor += 1
            groups: list[str] = []
            end = cursor
            for _ in range(3):
                group = read_group(text, end, "{", "}")
                if group is None:
                    break
                groups.append(group[0].strip())
                end = group[1]
                while end < len(text) and text[end].isspace():
                    end += 1
            if len(groups) != 3:
                unresolved.append((match.start(), r"unsupported or malformed \newacronym declaration"))
                continue
            key, short, long = groups
            declarations[key] = (short, long)
            ranges.append((match.start(), end))
            continue

        key_group = read_group(text, cursor, "{", "}")
        if key_group is None:
            unresolved.append((match.start(), r"malformed \DeclareAcronym key"))
            continue
        option_group = read_group(text, key_group[1], "{", "}")
        if option_group is None:
            unresolved.append((match.start(), r"malformed \DeclareAcronym properties"))
            continue
        properties: dict[str, str] = {}
        fields: list[str] = []
        field_start = 0
        brace_depth = 0
        for index, char in enumerate(option_group[0]):
            if char == "{" and not is_escaped(option_group[0], index):
                brace_depth += 1
            elif char == "}" and not is_escaped(option_group[0], index):
                brace_depth -= 1
            elif char == "," and brace_depth == 0:
                fields.append(option_group[0][field_start:index])
                field_start = index + 1
        fields.append(option_group[0][field_start:])
        for field in fields:
            key_value = field.split("=", 1)
            if len(key_value) != 2:
                continue
            property_name, value = (part.strip() for part in key_value)
            if property_name in {"short", "long"}:
                value = value.strip()
                if value.startswith("{") and value.endswith("}"):
                    value = value[1:-1].strip()
                properties[property_name] = value
        if set(properties) != {"short", "long"}:
            unresolved.append((match.start(), r"unsupported nested \DeclareAcronym properties"))
            continue
        declarations[key_group[0].strip()] = (properties["short"], properties["long"])
        ranges.append((match.start(), option_group[1]))
    return declarations, ranges, unresolved


def load_strict_terms(
    vocab_root: Path | None, project_terms: Path | None
) -> tuple[tuple[terminology_table.TermEntry, ...], dict[str, object], dict[str, object]]:
    default_root = Path(__file__).resolve().parents[2] / "style-vocab" / "vocab"
    root = vocab_root.resolve() if vocab_root else default_root
    global_path = root / "术语.md"
    global_table: terminology_table.ParsedTable | None = None
    project_table: terminology_table.ParsedTable | None = None
    global_source: dict[str, object] = {"path": None, "sha256": None, "rows": 0}
    project_source: dict[str, object] = {"path": None, "sha256": None, "rows": 0}
    if global_path.is_file():
        global_table = terminology_table.parse_table(global_path)
        payload = global_path.read_bytes()
        global_source = {
            "path": str(global_path.resolve()),
            "sha256": sha256_bytes(payload),
            "rows": len(global_table.entries),
        }
    if project_terms is not None:
        project_path = project_terms.resolve()
        project_table = terminology_table.parse_table(project_path)
        payload = project_path.read_bytes()
        project_source = {
            "path": str(project_path),
            "sha256": sha256_bytes(payload),
            "rows": len(project_table.entries),
        }
    if global_table is None and project_table is None:
        raise terminology_table.TerminologyError("neither a valid global nor project terminology table is available")
    if global_table is None:
        global_table = terminology_table.ParsedTable((), (), 3)
    return terminology_table.merge_tables(global_table, project_table), global_source, project_source


def build_strict_alias_map(
    entries: Sequence[terminology_table.TermEntry],
) -> dict[str, terminology_table.TermEntry]:
    aliases: dict[str, terminology_table.TermEntry] = {}
    for entry in entries:
        for alias in entry.abbreviations:
            if alias in aliases:
                raise terminology_table.TerminologyError(
                    f"abbreviation conflict for {alias}: '{aliases[alias].chinese}' and '{entry.chinese}'"
                )
            aliases[alias] = entry
    return aliases


class StrictDocumentInputError(ValueError):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


def read_strict_document(path: Path) -> StrictDocument:
    suffix = path.suffix.lower()
    if suffix not in FORMAT_BY_SUFFIX:
        raise StrictDocumentInputError(
            "unsupported_format", f"unsupported input format: {path}"
        )
    payload = path.read_bytes()
    text = payload.decode("utf-8-sig")
    if not text.strip():
        raise StrictDocumentInputError("empty_input", f"empty input: {path}")
    resolved = path.resolve()
    source_map = SourceMap(text)
    if FORMAT_BY_SUFFIX[suffix] == "markdown":
        scopes, parser_unresolved = parse_markdown(text, source_map, str(resolved))
    else:
        scopes, parser_unresolved = parse_latex(text, source_map, str(resolved))
    return StrictDocument(
        resolved,
        text,
        payload,
        source_map,
        tuple(scopes),
        tuple(parser_unresolved),
    )


def latex_include_targets(document: StrictDocument) -> list[LatexInclude]:
    result: list[LatexInclude] = []
    for finding in document.parser_unresolved:
        if finding.get("rule_id") != "LATEX_EXTERNAL_FILE":
            continue
        evidence = str(finding.get("evidence", ""))
        match = re.fullmatch(r"\\(?:input|include)(?![A-Za-z@])\s*\{(?P<target>[^{}]+)\}", evidence)
        if match is None:
            continue
        line_number = int(finding.get("line", 1))
        line_start = document.source_map.line_starts[line_number - 1]
        local_start = document.text.find(evidence, line_start)
        if local_start < 0:
            continue
        start = local_start
        end = local_start + len(evidence)
        target = Path(match.group("target").strip())
        if not target.suffix:
            target = target.with_suffix(".tex")
        result.append(
            LatexInclude(start, end, evidence, (document.path.parent / target).resolve())
        )
    return result


def build_strict_units(
    documents: Sequence[StrictDocument],
) -> tuple[list[StrictUnit], list[dict[str, object]], list[dict[str, object]]]:
    by_path = {document.path: document for document in documents}
    unresolved: list[dict[str, object]] = []
    body_units: list[StrictUnit] = []
    visited: set[Path] = set()
    active: list[Path] = []

    def body_scope(document: StrictDocument) -> Scope:
        return next(
            (scope for scope in document.scopes if scope.kind == "body"),
            Scope("body", "body", document.text, 0),
        )

    def append_latex_body(document: StrictDocument) -> None:
        if document.path in active:
            chain = " -> ".join(str(item) for item in active + [document.path])
            raise ValueError(f"LaTeX input cycle: {chain}")
        active.append(document.path)
        visited.add(document.path)
        scope = body_scope(document)
        includes = latex_include_targets(document)
        cursor = 0
        for include in includes:
            if include.start > cursor:
                body_units.append(
                    StrictUnit("body", "body", scope.text[cursor : include.start], cursor, document)
                )
            if include.target in by_path:
                append_latex_body(by_path[include.target])
            else:
                unresolved.append(
                    unresolved_finding(
                        str(document.path),
                        document.source_map,
                        include.start,
                        "LATEX_EXTERNAL_FILE",
                        "The referenced LaTeX file was not supplied in this audit input set.",
                        include.evidence,
                    )
                )
            cursor = include.end
        if cursor < len(scope.text):
            body_units.append(
                StrictUnit("body", "body", scope.text[cursor:], cursor, document)
            )
        active.pop()

    for document in documents:
        body = body_scope(document)
        if FORMAT_BY_SUFFIX[document.path.suffix.lower()] == "latex":
            continue
        body_units.append(StrictUnit("body", "body", body.text, body.start_offset, document))

    root_tex = next(
        (document for document in documents if FORMAT_BY_SUFFIX[document.path.suffix.lower()] == "latex"),
        None,
    )
    if root_tex is not None:
        append_latex_body(root_tex)
        for document in documents:
            if FORMAT_BY_SUFFIX[document.path.suffix.lower()] != "latex":
                continue
            if document.path not in visited:
                unresolved.append(
                    unresolved_finding(
                        str(document.path), document.source_map, 0, "LATEX_INPUT_UNLINKED",
                        "This supplied LaTeX file is not included from the first LaTeX input.",
                        document.path.name,
                    )
                )

    units = list(body_units)
    for document in documents:
        multiple = len(documents) > 1
        prefix = document.path.name + "#" if multiple else ""
        for scope in document.scopes:
            if scope.kind == "body":
                continue
            units.append(
                StrictUnit(prefix + scope.scope_id, scope.kind, scope.text, scope.start_offset, document)
            )
    return units, unresolved, []


def strict_parse_error_report(
    paths: Sequence[Path], language: str, strict_acronyms: bool,
    code: str, message: str, error_path: Path | None = None, line: int | None = None,
) -> dict[str, object]:
    error: dict[str, object] = {"code": code, "message": message}
    if error_path is not None:
        error["path"] = str(error_path.resolve())
    if line is not None:
        error["line"] = line
    categories = {name: [] for name in ("blocking_findings", *CATEGORY_NAMES)}
    return {
        "schema_version": "2.0",
        "status": "parse_error",
        "mode": {"language": language, "strict_acronyms": strict_acronyms},
        "inputs": [],
        "terms_sources": {"global_terms": None, "project_terms": None},
        "scopes": [],
        **categories,
        "counts": {"blocking_findings": 0, **{name: 0 for name in CATEGORY_NAMES}, "total": 0},
        "error": error,
    }


def strict_make_finding(
    category: str,
    rule_id: str,
    unit: StrictUnit,
    offset: int,
    token: str,
    message: str,
    evidence: str,
) -> dict[str, object]:
    finding = make_finding(
        rule_id,
        "acronym",
        str(unit.document.path),
        unit.document.source_map,
        unit.start_offset + offset,
        unit.scope_id,
        message,
        evidence,
    )
    finding["_category"] = category
    finding["_group_token"] = token
    return finding


def merge_strict_findings(findings: Sequence[dict[str, object]]) -> dict[str, list[dict[str, object]]]:
    grouped: dict[tuple[str, str, str], list[dict[str, object]]] = {}
    for finding in findings:
        key = (
            str(finding.get("rule_id", "")),
            str(finding.get("scope", "")),
            str(finding.get("_group_token", "")),
        )
        grouped.setdefault(key, []).append(finding)
    result = {name: [] for name in ("blocking_findings", *CATEGORY_NAMES)}
    for items in grouped.values():
        first = dict(items[0])
        category = str(first.pop("_category"))
        token = str(first.pop("_group_token"))
        for item in items[1:]:
            item_evidence = str(item.get("evidence", ""))
            if item_evidence and item_evidence not in str(first.get("evidence", "")):
                first["evidence"] = str(first.get("evidence", "")) + " | " + item_evidence
        if len(items) > 1:
            first["evidence"] = f"{first.get('evidence', token)} (count={len(items)})"
        result[category].append(first)
    for category in result:
        result[category] = stable_sort(result[category])
    return result


def strict_acronym_findings(
    units: Sequence[StrictUnit],
    aliases: dict[str, terminology_table.TermEntry],
    declarations_by_path: dict[Path, dict[str, tuple[str, str]]],
) -> dict[str, list[dict[str, object]]]:
    raw_findings: list[dict[str, object]] = []
    alias_set = set(aliases)
    names = {
        token for token, entry in aliases.items()
        if entry.chinese.startswith(("【型号】", "【专有名称】"))
    }
    definitions: list[tuple[int, StrictOccurrence, str, bool]] = []
    definitions_by_unit: dict[int, set[tuple[int, str]]] = {}

    for unit_index, unit in enumerate(units):
        markdown = FORMAT_BY_SUFFIX.get(unit.document.path.suffix.lower()) == "markdown"
        visible = mask_inline_markup(unit.text, markdown=markdown)
        parentheticals = strict_parenthetical_abbreviations(visible, alias_set)
        unit_definitions: set[tuple[int, str]] = set()
        for parenthetical, occurrence, numbered in parentheticals:
            entry = aliases.get(occurrence.token)
            if entry is None:
                continue
            members = strict_range_members(numbered, alias_set) if numbered else (occurrence.token,)
            if not members or any(token not in aliases for token in members):
                continue
            if any(aliases[token] is not entry for token in members):
                raw_findings.append(
                    strict_make_finding(
                        "blocking_findings", "ACR_EXPANSION_MISMATCH", unit, occurrence.start,
                        occurrence.token, "A numbered range must refer to one terminology entry.",
                        parenthetical.group(),
                    )
                )
                continue
            if occurrence.token in names:
                continue
            candidates = strict_expansion_candidates(visible, parenthetical, occurrence)
            matched, ambiguous_chinese, observed = strict_match_expansion(candidates, entry, numbered)
            for token in members:
                member = StrictOccurrence(token, occurrence.start, occurrence.end, "definition")
                definitions.append((unit_index, member, observed, matched))
                if matched:
                    unit_definitions.add((occurrence.start, token))
            if not matched:
                if ambiguous_chinese:
                    raw_findings.append(
                        strict_make_finding(
                            "unresolved", "ACR_EXPANSION_UNRESOLVED", unit, occurrence.start,
                            occurrence.token,
                            "The Chinese expansion boundary cannot be determined reliably.",
                            visible[parenthetical.start() : parenthetical.end()],
                        )
                    )
                else:
                    raw_findings.append(
                        strict_make_finding(
                            "blocking_findings", "ACR_EXPANSION_MISMATCH", unit,
                            occurrence.start, occurrence.token,
                            "The explicit expansion does not match the approved terminology entry.",
                            visible[parenthetical.start() : parenthetical.end()],
                        )
                    )
        definitions_by_unit[unit_index] = unit_definitions

    forms_by_token: dict[str, set[str]] = {}
    valid_definitions_by_scope: dict[str, set[str]] = {}
    for unit_index, occurrence, observed, matched in definitions:
        unit = units[unit_index]
        if observed:
            forms_by_token.setdefault(occurrence.token, set()).add(observed)
        if matched:
            valid_definitions_by_scope.setdefault(unit.scope_id, set()).add(occurrence.token)
    document_units: dict[Path, StrictUnit] = {}
    for unit in units:
        document_units.setdefault(unit.document.path, unit)
    for path, declarations in declarations_by_path.items():
        unit = document_units.get(path)
        if unit is None:
            continue
        macro_scope = f"{path.name}#macro-declarations"
        for key, (short, long) in declarations.items():
            short_text = re.sub(r"\\[A-Za-z@]+\*?", "", short)
            token = " ".join(match.group(0) for match in STRICT_TOKEN_RE.finditer(short_text))
            entry = aliases.get(token)
            if entry is None:
                raw_findings.append(
                    strict_make_finding(
                        "blocking_findings", "ACR_NOT_WHITELISTED", unit, 0, token or key,
                        "The LaTeX acronym declaration is not in the approved terminology whitelist.",
                        f"{short} ({key})",
                    )
                )
                continue
            matched, _, observed = strict_match_expansion([long], entry)
            if not matched:
                raw_findings.append(
                    strict_make_finding(
                        "blocking_findings", "ACR_EXPANSION_MISMATCH", unit, 0, token,
                        "The LaTeX acronym declaration does not match the approved terminology entry.",
                        f"{long} ({token})",
                    )
                )
                continue
            forms_by_token.setdefault(token, set()).add(observed or normalize_expansion(long))
            valid_definitions_by_scope.setdefault(macro_scope, set()).add(token)
    conflicting = {token for token, forms in forms_by_token.items() if len(forms) > 1}
    for token in sorted(conflicting):
        first = next((item for item in definitions if item[1].token == token), None)
        if first is None:
            continue
        first_index, first_occurrence, _, _ = first
        raw_findings.append(
            strict_make_finding(
                "blocking_findings", "ACR_CONFLICTING_MAPPING", units[first_index],
                first_occurrence.start, token,
                "The manuscript contains conflicting explicit expansions for one acronym.",
                f"{token}: " + " | ".join(sorted(forms_by_token[token])),
            )
        )

    known_scope_definitions = {
        token: {scope for scope, tokens in valid_definitions_by_scope.items() if token in tokens}
        for token in alias_set
    }
    seen_in_scope: dict[str, set[str]] = {}
    # Process each scope in logical document order. The body scope is shared by
    # all supplied manuscript files and follows the LaTeX include expansion.
    for unit_index, unit in enumerate(units):
        markdown = FORMAT_BY_SUFFIX.get(unit.document.path.suffix.lower()) == "markdown"
        visible = mask_inline_markup(unit.text, markdown=markdown)
        declarations = declarations_by_path.get(unit.document.path, {})
        candidate_text = list(visible)
        events: list[StrictOccurrence] = []
        for macro in re.finditer(r"\\(?P<name>[A-Za-z@]+)\s*\{(?P<key>[^{}]+)\}", unit.text):
            name = macro.group("name")
            key = macro.group("key").strip()
            if name not in STRICT_MACRO_COMMANDS and not name.startswith(("ac", "gls")):
                continue
            if name not in STRICT_MACRO_COMMANDS or key not in declarations:
                raw_findings.append(
                    strict_make_finding(
                        "unresolved", "ACR_MACRO_UNRESOLVED", unit, macro.start(), key,
                        "The acronym macro variant or key is not supported by a visible declaration.",
                        macro.group(0),
                    )
                )
                replace_range(candidate_text, macro.start(), macro.end())
                continue
            short, long = declarations[key]
            short_text = re.sub(r"\\[A-Za-z@]+\*?", "", short)
            token = " ".join(match.group(0) for match in STRICT_TOKEN_RE.finditer(short_text))
            if name in {"acp", "glspl"} and token + "s" in alias_set:
                token += "s"
            events.append(StrictOccurrence(token, macro.start(), macro.end(), "macro:" + name, key))
            replace_range(candidate_text, macro.start(), macro.end())
        events.extend(strict_candidate_occurrences("".join(candidate_text), alias_set))
        events.sort(key=lambda item: (item.start, item.end))
        scope_seen = seen_in_scope.setdefault(unit.scope_id, set())
        valid_definitions = definitions_by_unit[unit_index]
        for occurrence in events:
            token = occurrence.token
            if occurrence.kind == "model_review":
                raw_findings.append(
                    strict_make_finding(
                        "review_candidates", "ACR_MODEL_REVIEW", unit,
                        occurrence.start, token,
                        "A numeric equipment-like token lacks enough instrument context for automatic exemption.",
                        token,
                    )
                )
                continue
            entry = aliases.get(token)
            if entry is None:
                if token not in STRICT_BASE_EXEMPT:
                    raw_findings.append(
                        strict_make_finding(
                            "blocking_findings", "ACR_NOT_WHITELISTED", unit,
                            occurrence.start, token,
                            "Acronym is not in the approved global or project terminology whitelist.",
                            token,
                        )
                    )
                continue
            if token in names:
                continue
            if occurrence.kind.startswith("macro:"):
                mode = occurrence.kind.split(":", 1)[1]
                prior = token in scope_seen
                is_definition = mode in {"first", "first_once"} and not prior
                if mode == "long":
                    continue
            else:
                is_definition = (occurrence.start, token) in valid_definitions
                prior = token in scope_seen
            if is_definition:
                if prior:
                    raw_findings.append(
                        strict_make_finding(
                            "review_candidates", "ACR_REDUNDANT_EXPANSION", unit,
                            occurrence.start, token,
                            "The acronym has already been defined in this scope.", token,
                        )
                    )
                scope_seen.add(token)
                continue
            if token in scope_seen or token in STRICT_BASE_EXEMPT:
                continue
            other_scopes = known_scope_definitions.get(token, set()) - {unit.scope_id}
            if other_scopes:
                raw_findings.append(
                    strict_make_finding(
                        "safe_findings", "ACR_SCOPE_REDEFINITION", unit,
                        occurrence.start, token,
                        "This independent scope uses a defined acronym before defining it locally.",
                        token,
                    )
                )
            else:
                raw_findings.append(
                    strict_make_finding(
                        "blocking_findings", "ACR_UNDEFINED", unit,
                        occurrence.start, token,
                        "The approved acronym is used before its first definition in this scope.",
                        token,
                    )
                )
            scope_seen.add(token)

    for unit_index, unit in enumerate(units):
        if unit.kind != "abstract" or not definitions_by_unit[unit_index]:
            continue
        scope_text = mask_inline_markup(
            unit.text,
            markdown=FORMAT_BY_SUFFIX.get(unit.document.path.suffix.lower()) == "markdown",
        )
        occurrences = strict_candidate_occurrences(scope_text, alias_set)
        for start, token in sorted(definitions_by_unit[unit_index]):
            if sum(1 for item in occurrences if item.token == token) == 1:
                raw_findings.append(
                    strict_make_finding(
                        "safe_findings", "ACR_ABSTRACT_SINGLE_USE", unit,
                        start, token,
                        "An acronym used once in the abstract can remain written in full.",
                        scope_text[max(0, start - 50) : start + len(token)],
                    )
                )

    return merge_strict_findings(raw_findings)


def strict_language_scopes(
    document: StrictDocument, language: str, prefix: str
) -> list[Scope]:
    selected: list[Scope] = []
    for scope in document.scopes:
        scope_id = prefix + scope.scope_id
        if language == "zh":
            continue
        if language == "en":
            selected.append(Scope(scope_id, scope.kind, scope.text, scope.start_offset))
            continue
        offset = 0
        for paragraph in re.finditer(r"[^\n]+(?:\n(?!\s*$)[^\n]+)*", scope.text):
            text = paragraph.group(0)
            if not re.search(r"[\u3400-\u4dbf\u4e00-\u9fff]", text):
                selected.append(
                    Scope(
                        f"{scope_id}:paragraph:{len(selected) + 1}",
                        scope.kind,
                        text,
                        scope.start_offset + paragraph.start(),
                    )
                )
            offset = paragraph.end()
        if not offset and scope.text and not re.search(
            r"[\u3400-\u4dbf\u4e00-\u9fff]", scope.text
        ):
            selected.append(Scope(scope_id, scope.kind, scope.text, scope.start_offset))
    return selected


FINAL_MARKERS = {
    "SIM_DATA_RESIDUAL": re.compile(MARK_TAG.pattern + r"|\\simval\b", re.I),
    "SIM_NOTE_RESIDUAL": re.compile(
        r"%[ \t]*SIM-DATA-NOTE\b|^[ \t]*(?:>[ \t]*)?"
        r"(?:带底色数值为模拟数据|Highlighted values are simulated\.)"
        rf"|^ {{0,3}}#{{1,6}}[ \t]+{SIM_SOURCES}[ \t#]*\r?$", re.I | re.M
    ),
    "TEMP_PLACEHOLDER_RESIDUAL": re.compile(r"\bTEMP-(?:FIG|(?:REF|BIO)-RESERVE)\b|\\reserve\b"),
}
IMAGE_SOURCE = re.compile(
    r"!\[[^\]\n]*\]\(\s*<?(?P<inline>[^>\s)]+)|"
    r"^ {0,3}\[(?P<label>[^\]\n]+)\]:\s*<?(?P<reference>[^>\s]+)|"
    r"""<img\b[^>]*?\s+src\s*=\s*["']?(?P<html>[^"'>\s]+)|"""
    r"\\includegraphics\*?\s*(?:\[[^\]]*\]\s*)?\{(?P<tex>[^{}]+)\}", re.I | re.M
)


def final_residuals(document: StrictDocument) -> list[dict[str, object]]:
    text = document.text
    findings = []

    def add(rule: str, match: re.Match[str]) -> None:
        findings.append(make_finding(
            rule, "final", str(document.path), document.source_map, match.start(),
            "document", "Replace or remove this draft item before submission.", match[0],
        ))

    for rule, pattern in FINAL_MARKERS.items():
        for match in pattern.finditer(text):
            add(rule, match)
    labels = {(label or alt).casefold() for alt, label in re.findall(
        r"!\[([^\]\n]*)\](?!\()(?:\[([^\]\n]*)\])?", text
    )}
    for match in IMAGE_SOURCE.finditer(text):
        if match["label"] and match["label"].casefold() not in labels:
            continue
        source = match["inline"] or match["reference"] or match["html"] or match["tex"]
        if re.search(r"_sim(?:\.[^./\\]+)?$", re.split(r"[?#]", source.strip())[0], re.I):
            add("SIM_FIGURE_RESIDUAL", match)
    return findings


def citation_findings(documents: Sequence[StrictDocument]) -> dict[str, list[dict[str, object]]]:
    """Check citation keys and body links to papers in Markdown inputs."""

    result: dict[str, list[dict[str, object]]] = {
        "blocking_findings": [], "review_candidates": [], "unresolved": [],
    }
    markdown = [d for d in documents if FORMAT_BY_SUFFIX[d.path.suffix.lower()] == "markdown"]
    declared = {
        d.path: citation_checks.declared_bibliographies(d.text, d.path.parent) for d in markdown
    }
    # A supplement without its own front matter shares the bibliography of the other inputs.
    shared = list(dict.fromkeys(path for paths in declared.values() for path in paths))
    for document in markdown:
        visible = mask_markdown_code_spans(
            mask_markdown_html_comments(mask_markdown_fences(document.text)[0])[0]
        )
        checks = [
            ("blocking_findings" if issue.blocking else "unresolved", "CITATION_KEY_UNRESOLVED", issue)
            for issue in citation_checks.key_issues(visible, declared[document.path] or shared)
        ] + [
            ("review_candidates", "PAPER_LINK_IN_BODY", issue)
            for issue in citation_checks.paper_links(visible, parse_markdown_headings(visible))
        ]
        for category, rule, issue in checks:
            result[category].append(make_finding(
                rule, "citation", str(document.path), document.source_map, issue.offset,
                "document", issue.message, issue.evidence,
            ))
    return result


def audit_strict_paths(
    paths: Sequence[Path],
    language: str,
    vocab_root: Path | None,
    project_terms: Path | None,
    *,
    final: bool = False,
) -> dict[str, object]:
    normalized_paths = [path.resolve() for path in paths]
    if len(set(normalized_paths)) != len(normalized_paths):
        return strict_parse_error_report(
            paths, language, True, "duplicate_input", "The same input file was supplied more than once."
        )
    documents: list[StrictDocument] = []
    for path in paths:
        try:
            documents.append(read_strict_document(path))
        except UnicodeDecodeError as exc:
            try:
                payload = path.read_bytes()
                line = payload[: exc.start].count(b"\n") + 1
            except OSError:
                line = None
            return strict_parse_error_report(
                paths, language, True, "invalid_utf8", str(exc), path, line
            )
        except OSError as exc:
            return strict_parse_error_report(
                paths, language, True, "input_unreadable", str(exc), path
            )
        except StrictDocumentInputError as exc:
            return strict_parse_error_report(
                paths, language, True, exc.code, str(exc), path
            )
        except (IndexError, ValueError) as exc:
            return strict_parse_error_report(
                paths, language, True, "structure_parse_failed", str(exc), path
            )

    try:
        entries, global_source, project_source = load_strict_terms(vocab_root, project_terms)
        aliases = build_strict_alias_map(entries)
    except (terminology_table.TerminologyError, OSError, UnicodeError) as exc:
        path = project_terms if project_terms and not project_terms.is_file() else None
        return strict_parse_error_report(
            paths, language, True, "invalid_terms_file", str(exc), path
        )

    declarations_by_path: dict[Path, dict[str, tuple[str, str]]] = {}
    macro_unresolved: list[dict[str, object]] = []
    for document in documents:
        if FORMAT_BY_SUFFIX[document.path.suffix.lower()] != "latex":
            continue
        declaration_source, _ = mask_latex_opaque(document.text)
        declarations, _, issues = parse_latex_acronym_declarations(declaration_source)
        declarations_by_path[document.path] = declarations
        for offset, message in issues:
            macro_unresolved.append(
                unresolved_finding(
                    str(document.path), document.source_map, offset,
                    "ACR_MACRO_UNRESOLVED", message, document.text[offset : offset + 80],
                )
            )

    try:
        units, input_unresolved, _ = build_strict_units(documents)
    except ValueError as exc:
        return strict_parse_error_report(
            paths, language, True, "latex_input_cycle", str(exc)
        )

    parser_unresolved: list[dict[str, object]] = list(input_unresolved) + macro_unresolved
    for document in documents:
        for finding in document.parser_unresolved:
            if finding.get("rule_id") == "LATEX_EXTERNAL_FILE":
                evidence = str(finding.get("evidence", ""))
                if re.search(r"\\(?:input|include)(?![A-Za-z@])\s*\{", evidence):
                    continue
            parser_unresolved.append(finding)

    acronym_categories = strict_acronym_findings(units, aliases, declarations_by_path)
    if final:
        for document in documents:
            acronym_categories["blocking_findings"].extend(final_residuals(document))
    citations = citation_findings(documents)
    acronym_categories["blocking_findings"].extend(citations["blocking_findings"])
    extra_safe: list[dict[str, object]] = []
    extra_review: list[dict[str, object]] = citations["review_candidates"]
    extra_protected: list[dict[str, object]] = []
    extra_unresolved = parser_unresolved + citations["unresolved"]
    for document in documents:
        multiple = len(documents) > 1
        prefix = document.path.name + "#" if multiple else ""
        scopes = strict_language_scopes(document, language, prefix)
        if language == "en":
            extra_unresolved.extend(
                audit_supported_language(scopes, str(document.path), document.source_map)
            )
        if not scopes:
            continue
        caption_findings = audit_captions(scopes, str(document.path), document.source_map)
        defensive, protected = audit_language_boundaries(
            scopes, str(document.path), document.source_map
        )
        negation = audit_negation_chains(
            scopes, document.text, str(document.path), document.source_map
        )
        repetition_safe, repetition_review = audit_repetition(
            scopes, document.text, str(document.path), document.source_map
        )
        extra_safe.extend(repetition_safe)
        extra_review.extend(caption_findings + defensive + negation + repetition_review)
        extra_protected.extend(protected)

    categories: dict[str, list[dict[str, object]]] = {
        "blocking_findings": stable_sort(acronym_categories["blocking_findings"]),
        "safe_findings": stable_sort(acronym_categories["safe_findings"] + extra_safe),
        "review_candidates": stable_sort(acronym_categories["review_candidates"] + extra_review),
        "protected_qualifiers": stable_sort(extra_protected),
        "unresolved": stable_sort(acronym_categories["unresolved"] + extra_unresolved),
    }
    counts = {name: len(items) for name, items in categories.items()}
    counts["total"] = sum(counts.values())
    if counts["blocking_findings"]:
        status = "blocked"
    elif counts["total"]:
        status = "has_findings"
    else:
        status = "clean"

    inputs = [
        {
            "path": str(document.path),
            "sha256": sha256_bytes(document.payload),
            "format": FORMAT_BY_SUFFIX[document.path.suffix.lower()],
        }
        for document in documents
    ]
    scope_records: list[dict[str, object]] = []
    for document in documents:
        prefix = document.path.name + "#" if len(documents) > 1 else ""
        for scope in document.scopes:
            scope_records.append(
                {
                    "id": "body" if scope.kind == "body" else prefix + scope.scope_id,
                    "kind": scope.kind,
                    "path": str(document.path),
                    "start_line": document.source_map.point(scope.start_offset)[0],
                }
            )
    return {
        "schema_version": "2.0",
        "status": status,
        "mode": {"language": language, "strict_acronyms": True},
        "inputs": inputs,
        "terms_sources": {"global_terms": global_source, "project_terms": project_source},
        "scopes": scope_records,
        **categories,
        "counts": counts,
        "error": None,
    }


def markdown_report(report: dict[str, object]) -> str:
    if report["schema_version"] == "2.0":
        inputs = report["inputs"]
        lines = [
            "# Manuscript Convention Audit",
            "",
            f"- Schema version: `{report['schema_version']}`",
            f"- Status: `{report['status']}`",
            f"- Language: `{report['mode']['language']}`",
            "- Inputs: " + ", ".join(f"`{item['path']}`" for item in inputs),
        ]
        if report["status"] == "parse_error":
            error = report["error"]
            lines.extend(["", "## Error", "", f"- `{error['code']}` {error['message']}"])
            return "\n".join(lines) + "\n"
        headings = (
            ("Blocking Findings", "blocking_findings"),
            ("Safe Findings", "safe_findings"),
            ("Review Candidates", "review_candidates"),
            ("Protected Qualifiers", "protected_qualifiers"),
            ("Unresolved", "unresolved"),
        )
        for title, key in headings:
            lines.extend(["", f"## {title}", ""])
            entries = report[key]
            if not entries:
                lines.append("- None.")
                continue
            for item in entries:
                lines.append(
                    f"- [{item['path']}:{item['line']}] `{item['rule_id']}` ({item['scope']}) "
                    f"{item['message']} Evidence: {item['evidence']}"
                )
        return "\n".join(lines) + "\n"

    input_info = report["input"]
    lines = [
        "# Manuscript Convention Audit",
        "",
        f"- Schema version: `{report['schema_version']}`",
        f"- Status: `{report['status']}`",
        f"- Input: `{input_info['path']}`",
        f"- SHA-256: `{input_info['sha256'] or 'unavailable'}`",
    ]
    if report["status"] == "parse_error":
        error = report["error"]
        lines.extend(
            [
                "",
                "## Error",
                "",
                f"- [{input_info['path']}:{error.get('line', 0)}] `{error['code']}` {error['message']}",
            ]
        )
        return "\n".join(lines) + "\n"

    headings = (
        ("Safe Findings", "safe_findings"),
        ("Review Candidates", "review_candidates"),
        ("Protected Qualifiers", "protected_qualifiers"),
        ("Unresolved", "unresolved"),
    )
    for title, key in headings:
        lines.extend(["", f"## {title}", ""])
        entries = report[key]
        if not entries:
            lines.append("- None.")
            continue
        for item in entries:
            lines.append(
                f"- [{item['path']}:{item['line']}] `{item['rule_id']}` ({item['scope']}) "
                f"{item['message']} Evidence: {item['evidence']}"
            )
    return "\n".join(lines) + "\n"


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", required=True, action="append", type=Path, help="UTF-8 Markdown or LaTeX manuscript input. Repeat for additional files.")
    parser.add_argument("--language", choices=("en", "zh", "mixed"), help="Manuscript language mode. Omission preserves the legacy English audit.")
    parser.add_argument("--final", action="store_true", help="Block simulated draft items and layout placeholders.")
    parser.add_argument("--strict-acronyms", action="store_true", help="Require every acronym to appear in the terminology whitelist.")
    parser.add_argument("--project-terms", type=Path, help="Project terminology Markdown table.")
    parser.add_argument("--vocab-root", type=Path, help="Directory containing the shared 术语.md table.")
    parser.add_argument("--format", dest="output_format", choices=("json", "markdown"), default="json")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    language = args.language or "en"
    is_legacy = (
        len(args.input) == 1
        and args.language in (None, "en")
        and not args.strict_acronyms
        and not args.final
        and args.project_terms is None
        and args.vocab_root is None
    )
    if is_legacy:
        report = audit_path(args.input[0])
    else:
        report = audit_strict_paths(
            args.input,
            language,
            args.vocab_root,
            args.project_terms,
            final=args.final,
        )
    if args.output_format == "json":
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        print(markdown_report(report), end="")
    return {"clean": 0, "has_findings": 1, "parse_error": 2, "blocked": 3}[str(report["status"])]


if __name__ == "__main__":
    raise SystemExit(main())

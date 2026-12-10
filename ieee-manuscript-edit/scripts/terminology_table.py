"""Shared parser and validator for global and project terminology tables."""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from typing import Sequence


class TerminologyError(ValueError):
    """A terminology table is malformed or contains a mapping conflict."""


@dataclass(frozen=True)
class TermEntry:
    chinese: str
    english: str
    abbreviations: tuple[str, ...]
    line: int
    source: Path


@dataclass(frozen=True)
class ParsedTable:
    entries: tuple[TermEntry, ...]
    overrides: tuple[tuple[str, str, int], ...]
    columns: int


def split_table_row(line: str) -> list[str]:
    """Split a Markdown table row while preserving escaped pipe characters."""
    value = line.strip()
    if value.startswith("|"):
        value = value[1:]
    if value.endswith("|") and not value.endswith(r"\|"):
        value = value[:-1]
    cells: list[str] = []
    current: list[str] = []
    escaped = False
    for char in value:
        if char == "|" and not escaped:
            cells.append("".join(current).replace(r"\|", "|").strip())
            current = []
            continue
        current.append(char)
        if char == "\\" and not escaped:
            escaped = True
        else:
            escaped = False
    cells.append("".join(current).replace(r"\|", "|").strip())
    return cells


def is_separator(line: str) -> bool:
    cells = split_table_row(line)
    return bool(cells) and all(re.fullmatch(r":?-{3,}:?", cell) for cell in cells)


def split_variants(value: str) -> tuple[str, ...]:
    variants = tuple(part.strip() for part in re.split(r"[;；]", value) if part.strip())
    if len(set(variants)) != len(variants):
        raise TerminologyError("duplicate abbreviation variant in one row")
    return variants


def parse_table(path: Path) -> ParsedTable:
    if not path.is_file():
        raise TerminologyError(f"terminology file does not exist: {path}")
    try:
        lines = path.read_text(encoding="utf-8-sig").splitlines()
    except (OSError, UnicodeError) as exc:
        raise TerminologyError(f"cannot read terminology file {path}: {exc}") from exc

    candidates: list[tuple[int, list[str], list[tuple[int, list[str]]]]] = []
    index = 0
    while index + 1 < len(lines):
        header = split_table_row(lines[index])
        if header not in (["中文", "英文"], ["中文", "英文", "缩写"]) or not is_separator(lines[index + 1]):
            index += 1
            continue
        start = index
        rows: list[tuple[int, list[str]]] = []
        index += 2
        while index < len(lines) and "|" in lines[index] and lines[index].strip():
            rows.append((index + 1, split_table_row(lines[index])))
            index += 1
        candidates.append((start, header, rows))

    if len(candidates) != 1:
        raise TerminologyError(f"expected exactly one 2-column or 3-column terminology table in {path}, found {len(candidates)}")

    table_start, header, rows = candidates[0]
    expected_columns = len(header)
    entries: list[TermEntry] = []
    seen_chinese: set[str] = set()
    seen_english: set[str] = set()
    seen_abbreviations: set[str] = set()
    for line_number, cells in rows:
        if len(cells) != expected_columns:
            raise TerminologyError(f"invalid column count in {path}:{line_number}: expected {expected_columns}, got {len(cells)}")
        chinese, english = cells[:2]
        abbreviation_text = cells[2] if expected_columns == 3 else ""
        if not chinese or not english:
            raise TerminologyError(f"empty Chinese or English term in {path}:{line_number}")
        normalized_english = re.sub(r"\s+", " ", english).strip().casefold()
        if chinese in seen_chinese:
            raise TerminologyError(f"duplicate Chinese term in {path}:{line_number}: {chinese}")
        if normalized_english in seen_english:
            raise TerminologyError(f"duplicate English term in {path}:{line_number}: {english}")
        abbreviations = split_variants(abbreviation_text)
        for abbreviation in abbreviations:
            if abbreviation in seen_abbreviations:
                raise TerminologyError(f"abbreviation appears in more than one row in {path}:{line_number}: {abbreviation}")
            seen_abbreviations.add(abbreviation)
        seen_chinese.add(chinese)
        seen_english.add(normalized_english)
        entries.append(TermEntry(chinese, english, abbreviations, line_number, path.resolve()))

    overrides: list[tuple[str, str, int]] = []
    for line_index in range(table_start - 1, -1, -1):
        raw = lines[line_index].strip()
        if not raw:
            if overrides:
                break
            continue
        match = re.fullmatch(r"<!--\s*overrides:\s*(.+?)\s*->\s*(.+?)\s*-->", raw)
        if match:
            overrides.append((match.group(1).strip(), match.group(2).strip(), line_index + 1))
            continue
        break
    overrides.reverse()
    return ParsedTable(tuple(entries), tuple(overrides), expected_columns)


def normalized_english(value: str) -> str:
    return re.sub(r"\s+", " ", value).strip().casefold()


def merge_tables(global_table: ParsedTable, project_table: ParsedTable | None = None) -> tuple[TermEntry, ...]:
    if project_table is None:
        if global_table.overrides:
            raise TerminologyError("override declarations are only valid in a project terminology table")
        return global_table.entries

    global_entries = list(global_table.entries)
    project_entries = list(project_table.entries)
    consumed_global: set[int] = set()
    merged: list[TermEntry] = []

    for project_entry in project_entries:
        matches = [
            index
            for index, global_entry in enumerate(global_entries)
            if project_entry.chinese == global_entry.chinese
            or normalized_english(project_entry.english) == normalized_english(global_entry.english)
        ]
        if len(matches) > 1:
            raise TerminologyError(f"project term matches multiple global entries: {project_entry.chinese}")
        if matches:
            consumed_global.add(matches[0])

    override_targets: set[int] = set()
    override_projects: set[int] = set()
    for global_chinese, project_chinese, line in project_table.overrides:
        global_matches = [i for i, item in enumerate(global_entries) if item.chinese == global_chinese]
        project_matches = [i for i, item in enumerate(project_entries) if item.chinese == project_chinese]
        if len(global_matches) != 1 or len(project_matches) != 1:
            raise TerminologyError(f"invalid override declaration at {project_table.entries[0].source}:{line}: both target rows must exist uniquely")
        global_index = global_matches[0]
        project_index = project_matches[0]
        if global_index in override_targets or project_index in override_projects:
            raise TerminologyError(f"duplicate override declaration at {project_table.entries[project_index].source}:{line}")
        global_aliases = set(global_entries[global_index].abbreviations)
        if not global_aliases.intersection(project_entries[project_index].abbreviations):
            raise TerminologyError(f"override does not replace a shared abbreviation at {project_table.entries[project_index].source}:{line}")
        override_targets.add(global_index)
        override_projects.add(project_index)
        consumed_global.add(global_index)

    for project_index, project_entry in enumerate(project_entries):
        for global_index, global_entry in enumerate(global_entries):
            shared = set(project_entry.abbreviations).intersection(global_entry.abbreviations)
            if not shared or global_index in consumed_global:
                continue
            same_term = project_entry.chinese == global_entry.chinese or normalized_english(project_entry.english) == normalized_english(global_entry.english)
            if not same_term:
                raise TerminologyError(f"abbreviation conflict for {sorted(shared)} between '{global_entry.chinese}' and '{project_entry.chinese}'")

    merged.extend(entry for index, entry in enumerate(global_entries) if index not in consumed_global)
    merged.extend(project_entries)

    alias_owners: dict[str, TermEntry] = {}
    for entry in merged:
        for abbreviation in entry.abbreviations:
            previous = alias_owners.get(abbreviation)
            if previous and previous.chinese != entry.chinese:
                raise TerminologyError(f"abbreviation conflict for {abbreviation}: '{previous.chinese}' and '{entry.chinese}'")
            alias_owners[abbreviation] = entry
    return tuple(merged)


def validate_vocab_terms(path: Path) -> tuple[TermEntry, ...]:
    return parse_table(path).entries

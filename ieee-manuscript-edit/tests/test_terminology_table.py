from __future__ import annotations

import shutil
import subprocess
import sys
from pathlib import Path

import pytest


SCRIPT_DIR = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPT_DIR))

import terminology_table as terms  # noqa: E402


@pytest.mark.parametrize("script", ["audit_manuscript_conventions.py", "audit_writing_memory.py"])
def test_audit_cli_leaves_installed_scripts_unchanged(tmp_path: Path, script: str) -> None:
    for name in (script, "terminology_table.py", "citation_checks.py"):
        shutil.copyfile(SCRIPT_DIR / name, tmp_path / name)
    # Ignore the caller's PYTHONDONTWRITEBYTECODE so a missing guard is observable.
    subprocess.run([sys.executable, "-E", "-X", "utf8", str(tmp_path / script), "--help"],
                   check=True, capture_output=True)
    assert not (tmp_path / "__pycache__").exists()


def write(path: Path, text: str) -> Path:
    path.write_text(text, encoding="utf-8")
    return path


def table(rows: str, header: str = "| 中文 | 英文 | 缩写 |\n|---|---|---|") -> str:
    return f"{header}\n{rows}\n"


def test_two_and_three_column_tables_are_supported(tmp_path: Path) -> None:
    old = write(tmp_path / "old.md", table("| 中频 | intermediate frequency |", "| 中文 | 英文 |\n|---|---|"))
    current = write(tmp_path / "new.md", table("| 调制 | modulation | QAM; QAMs；qSNR |"))

    old_entry = terms.parse_table(old).entries[0]
    current_entry = terms.parse_table(current).entries[0]

    assert old_entry.abbreviations == ()
    assert current_entry.abbreviations == ("QAM", "QAMs", "qSNR")


def test_escaped_pipe_is_preserved_inside_a_cell(tmp_path: Path) -> None:
    path = write(tmp_path / "terms.md", table(r"| 幅度\|相位 | amplitude | AP |"))

    assert terms.parse_table(path).entries[0].chinese == "幅度|相位"


@pytest.mark.parametrize(
    "rows",
    [
        "| 术语 | term | A | extra |",
        "|  | term | A |",
        "| 术语 | term | A;A |",
        "| 术语 | term | A |\n| 另一项 | another term | A |",
    ],
)
def test_invalid_rows_and_duplicate_variants_are_rejected(tmp_path: Path, rows: str) -> None:
    path = write(tmp_path / "terms.md", table(rows))

    with pytest.raises(terms.TerminologyError):
        terms.parse_table(path)


def test_same_term_project_row_replaces_global_aliases(tmp_path: Path) -> None:
    global_path = write(tmp_path / "global.md", table("| 调制 | modulation | MOD; M |") )
    project_path = write(tmp_path / "project.md", table("| 调制 | MODULATION | PM |"))

    merged = terms.merge_tables(terms.parse_table(global_path), terms.parse_table(project_path))

    assert len(merged) == 1
    assert merged[0].abbreviations == ("PM",)


def test_cross_term_alias_conflict_requires_valid_override(tmp_path: Path) -> None:
    global_path = write(tmp_path / "global.md", table("| 中频调制 | intermediate modulation | IM |"))
    project_text = table("| 索引调制 | index modulation | IM |")
    project_path = write(tmp_path / "project.md", project_text)

    with pytest.raises(terms.TerminologyError, match="abbreviation conflict"):
        terms.merge_tables(terms.parse_table(global_path), terms.parse_table(project_path))

    project_path.write_text("<!-- overrides: 中频调制 -> 索引调制 -->\n\n" + project_text, encoding="utf-8")
    merged = terms.merge_tables(terms.parse_table(global_path), terms.parse_table(project_path))

    assert [(entry.chinese, entry.abbreviations) for entry in merged] == [("索引调制", ("IM",))]


def test_override_must_target_unique_existing_rows(tmp_path: Path) -> None:
    global_path = write(tmp_path / "global.md", table("| 中频调制 | intermediate modulation | IM |"))
    project_path = write(
        tmp_path / "project.md",
        "<!-- overrides: 中频调制 -> 不存在 -->\n\n" + table("| 索引调制 | index modulation | IM |"),
    )

    with pytest.raises(terms.TerminologyError, match="invalid override declaration"):
        terms.merge_tables(terms.parse_table(global_path), terms.parse_table(project_path))

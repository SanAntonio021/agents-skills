from __future__ import annotations

import sys
from pathlib import Path

import pytest


SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))

import audit_manuscript_conventions as audit  # noqa: E402


BIB = "@article{smith-2020, title={A}}\n@book{li:2021,\n title={B}}\n@comment{note, x}\n"
FRONT = "---\nbibliography: refs.bib\n---\n\n"


def run(tmp_path: Path, *texts: str, bib: str | None = BIB, final: bool = False):
    vocab = tmp_path / "vocab"
    vocab.mkdir()
    (vocab / "术语.md").write_text(
        "| 中文 | 英文 | 缩写 |\n|---|---|---|\n| 误码率 | bit error rate | BER |\n", encoding="utf-8"
    )
    if bib is not None:
        (tmp_path / "refs.bib").write_text(bib, encoding="utf-8")
    paths = []
    for index, text in enumerate(texts):
        paths.append(tmp_path / f"paper{index}.md")
        paths[-1].write_text(text, encoding="utf-8")
    return audit.audit_strict_paths(paths, "zh", vocab, None, final=final)


def found(report, category: str, rule: str) -> list[str]:
    return [item["evidence"] for item in report[category] if item["rule_id"] == rule]


def bad_keys(report) -> list[str]:
    return found(report, "blocking_findings", "CITATION_KEY_UNRESOLVED")


def links(report) -> list[str]:
    return found(report, "review_candidates", "PAPER_LINK_IN_BODY")


def test_resolved_keys_pass(tmp_path):
    report = run(tmp_path, FRONT + "已有工作 [@smith-2020; @li:2021, p. 3] 与 @smith-2020。\n")
    assert report["status"] == "clean"


def test_missing_key_blocks_at_its_line(tmp_path):
    report = run(tmp_path, FRONT + "已有工作 [@smith-2020]。\n\n另见 [见 @wrong-2020, p. 3]。\n")
    assert report["status"] == "blocked" and bad_keys(report) == ["@wrong-2020"]
    assert report["blocking_findings"][0]["line"] == 7


def test_duplicate_cited_entry_blocks(tmp_path):
    report = run(tmp_path, FRONT + "[@smith-2020]\n", bib=BIB + "@misc{smith-2020, title={C}}\n")
    assert bad_keys(report) == ["@smith-2020"]


@pytest.mark.parametrize("text", [FRONT + "[@smith-2020]\n", "已有工作 [@smith-2020]。\n"])
def test_missing_or_undeclared_bibliography_blocks(tmp_path, text):
    assert len(bad_keys(run(tmp_path, text, bib=None))) == 1


@pytest.mark.parametrize("value", ['"refs.bib"', "[refs.bib]", "\n  - refs.bib", "refs.bib # 文献库"])
def test_front_matter_forms(tmp_path, value):
    report = run(tmp_path, f"---\ntitle: A\nbibliography: {value}\n---\n\n[@smith-2020] [@gone]\n")
    assert bad_keys(report) == ["@gone"]


def test_supplement_shares_declared_bibliography(tmp_path):
    report = run(tmp_path, FRONT + "[@smith-2020]\n", "补充 [@li:2021] 与 [@gone]。\n")
    assert bad_keys(report) == ["@gone"]


def test_non_bib_bibliography_is_reported_without_blocking(tmp_path):
    report = run(tmp_path, "---\nbibliography: refs.json\n---\n\n[@smith-2020]\n")
    assert not bad_keys(report)
    assert found(report, "unresolved", "CITATION_KEY_UNRESOLVED") == ["refs.json"]


def test_other_at_signs_are_not_keys(tmp_path):
    body = "见 @fig:setup，邮箱 a@b.com，代码 `[@x]`，公式 $a@b$。\n\n```\n[@y]\n```\n<!-- [@z] -->\n"
    assert not bad_keys(run(tmp_path, FRONT + body))


def test_numbered_draft_without_bibliography_is_untouched(tmp_path):
    assert run(tmp_path, "灵敏度为 −20 dB @10 GHz [1], [2]–[4]，[@me](https://example.com)。\n")["status"] == "clean"


@pytest.mark.parametrize("final", [False, True])
def test_body_paper_links_are_listed_but_do_not_block(tmp_path, final):
    body = (
        "降低[功耗](https://doi.org/10.1109/X.2017.1)，见 [Burr 等](https://arxiv.org/pdf/2408.1#page=3)。\n\n"
        "**[最小元](https://example.edu/book.pdf#page=68)**，另见 https://ieeexplore.ieee.org/document/1。\n"
        "[全文](../papers/a.pdf)，<https://dl.acm.org/doi/10.1145/1>。\n"
        "[旧刊](https://doi.org/10.1016/S0(99)1-2)\n"
    )
    report = run(tmp_path, body, final=final)
    assert len(links(report)) == 7
    assert report["status"] == "has_findings" and not report["blocking_findings"]


def test_normal_links_and_reference_lists_are_not_listed(tmp_path):
    text = (
        "[代码](https://github.com/a/b) 与 [网页](https://example.com)。\n\n"
        "![图 1](figs/a.pdf){width=8cm}\n\n"
        "[3] A. Author, “T,” 2020. [DOI](https://doi.org/10.1/3)\n\n"
        "## VII. 参考文献\n\n1. A. https://doi.org/10.1/1\n\n[2] B. [DOI](https://doi.org/10.1/2)\n"
    )
    assert not links(run(tmp_path, text))


def test_body_after_reference_list_is_checked(tmp_path):
    text = "## 参考文献\n\n1. https://doi.org/10.1/1\n\n## 附录 A\n\n[证明](https://doi.org/10.1/2)\n"
    assert links(run(tmp_path, text)) == ["[证明](https://doi.org/10.1/2)"]

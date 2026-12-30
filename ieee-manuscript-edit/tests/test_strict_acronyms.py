from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest


SKILL_DIR = Path(__file__).resolve().parents[1]
SCRIPT_PATH = SKILL_DIR / "scripts" / "audit_manuscript_conventions.py"
sys.path.insert(0, str(SCRIPT_PATH.parent))

import audit_manuscript_conventions as audit  # noqa: E402


def write(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8", newline="")
    return path


def terms_root(tmp_path: Path) -> Path:
    root = tmp_path / "vocab"
    write(
        root / "术语.md",
        """| 中文 | 英文 | 缩写 |
|---|---|---|
| 误码率 | bit error rate | BER |
| 正交频分复用 | orthogonal frequency division multiplexing | OFDM |
| 调制 | quadrature amplitude modulation | QAM; QAMs |
| 正交频分复用索引调制 | orthogonal frequency division multiplexing index modulation | OFDM-IM |
| 最大比合并 | maximal-ratio combining | IQ-MRC |
| 准信噪比 | quasi signal-to-noise ratio | qSNR |
| 增强移动宽带 | enhanced mobile broadband | eMBB |
| 直流 | direct current | dc; DC |
| 模数转换器 | analog-to-digital converter | ADC |
| 误块率 | block error rate | BLER |
""",
    )
    return root


def run_strict(
    paths: list[Path], vocab_root: Path, language: str = "en", project_terms: Path | None = None
) -> dict[str, object]:
    return audit.audit_strict_paths(paths, language, vocab_root, project_terms)


def findings(report: dict[str, object], category: str, rule_id: str) -> list[dict[str, object]]:
    return [item for item in report[category] if item["rule_id"] == rule_id]


def test_v2_schema_and_strict_gate_blocks_self_defined_unknown_acronyms(tmp_path: Path) -> None:
    vocab = terms_root(tmp_path)
    source = write(tmp_path / "paper.md", "# Abstract\n\nNovel signal metric (NSM) is proposed.\n")

    report = run_strict([source], vocab)

    assert set(report) == {
        "schema_version", "status", "mode", "inputs", "terms_sources", "scopes",
        "blocking_findings", "safe_findings", "review_candidates", "protected_qualifiers",
        "unresolved", "counts", "error",
    }
    assert report["schema_version"] == "2.0"
    assert report["status"] == "blocked"
    assert findings(report, "blocking_findings", "ACR_NOT_WHITELISTED")


def test_chinese_scopes_and_bilingual_expansions_are_checked(tmp_path: Path) -> None:
    vocab = terms_root(tmp_path)
    source = write(
        tmp_path / "paper.md",
        "# 摘要\n\n本文测量误码率（BER），并采用正交频分复用调制。\n\n# 正文\n\nBER低于阈值。\n",
    )

    report = run_strict([source], vocab, language="zh")

    assert not report["blocking_findings"]
    assert any(item["id"] == "abstract" for item in report["scopes"])
    assert any(item["kind"] == "body" for item in report["scopes"])
    assert findings(report, "safe_findings", "ACR_SCOPE_REDEFINITION")


def test_mismatched_expansion_blocks_and_unbounded_chinese_is_unresolved(tmp_path: Path) -> None:
    vocab = terms_root(tmp_path)
    wrong = write(tmp_path / "wrong.md", "误码率 (quadrature amplitude modulation, BER) was reported.\n")
    ambiguous = write(tmp_path / "ambiguous.md", "链路性能中（BER）。\n")

    wrong_report = run_strict([wrong], vocab, language="mixed")
    ambiguous_report = run_strict([ambiguous], vocab, language="zh")

    assert findings(wrong_report, "blocking_findings", "ACR_EXPANSION_MISMATCH")
    assert findings(ambiguous_report, "unresolved", "ACR_EXPANSION_UNRESOLVED")


def subband_terms(tmp_path: Path, members: str = "SB1;SB2;SB3;SB4;SB5;SB6") -> Path:
    return write(
        tmp_path / "术语.md",
        "| 中文 | 英文 | 缩写 |\n|---|---|---|\n"
        f"| 子带 | subband 1–6 | {members} |\n",
    )


@pytest.mark.parametrize(
    ("language", "definition"),
    [
        ("zh", "六个子带（SB1–SB6）"),
        ("zh", "子带 1–6（SB1–SB6）"),
        ("zh", "子带 1-6（SB1-SB6）"),
        ("en", "Six subbands (SB1–SB6)"),
        ("en", "Subbands 1–6 (SB1-SB6)"),
    ],
)
def test_numbered_range_defines_each_registered_member(
    tmp_path: Path, language: str, definition: str
) -> None:
    source = write(tmp_path / "paper.md", f"{definition}. SB1, SB2, SB3, SB4, SB5, SB6. SB2-SB4.\n")
    report = run_strict([source], terms_root(tmp_path), language, subband_terms(tmp_path))

    assert report["status"] == "clean"


def test_numbered_subrange_defines_only_its_own_members(tmp_path: Path) -> None:
    source = write(tmp_path / "paper.md", "Subbands (SB2–SB4) were tested. SB1, SB3 and SB5.\n")
    report = run_strict([source], terms_root(tmp_path), "en", subband_terms(tmp_path))

    assert report["counts"]["total"] == 2
    assert {item["evidence"] for item in findings(report, "blocking_findings", "ACR_UNDEFINED")} == {"SB1", "SB5"}


@pytest.mark.parametrize("dash", ["–", "-"])
def test_numbered_range_requires_all_members_in_one_row(tmp_path: Path, dash: str) -> None:
    source = write(tmp_path / "paper.md", f"六个子带（SB1{dash}SB6）。SB3。\n")
    vocab = terms_root(tmp_path)
    project = subband_terms(tmp_path, "SB1;SB2;SB3;SB5;SB6")
    report = run_strict([source], vocab, "zh", project)

    unknown = findings(report, "blocking_findings", "ACR_NOT_WHITELISTED")
    assert [item["evidence"] for item in unknown] == ["SB4"]
    assert findings(report, "blocking_findings", "ACR_UNDEFINED")

    write(project, project.read_text(encoding="utf-8") + "| 另一条目 | other label | SB4 |\n")
    split = run_strict([source], vocab, "zh", project)
    assert findings(split, "blocking_findings", "ACR_EXPANSION_MISMATCH")
    assert findings(split, "blocking_findings", "ACR_UNDEFINED")


@pytest.mark.parametrize(
    ("definition", "category", "rule"),
    [
        ("其他标签（SB1–SB6）", "unresolved", "ACR_EXPANSION_UNRESOLVED"),
        ("子带 2–6（SB1-SB6）", "unresolved", "ACR_EXPANSION_UNRESOLVED"),
        ("Other labels (SB1-SB6)", "blocking_findings", "ACR_EXPANSION_MISMATCH"),
        ("Subband 1–6 (SB2–SB4)", "blocking_findings", "ACR_EXPANSION_MISMATCH"),
    ],
)
def test_numbered_range_with_wrong_expansion_defines_nothing(
    tmp_path: Path, definition: str, category: str, rule: str
) -> None:
    source = write(tmp_path / "paper.md", f"{definition}. SB3.\n")
    report = run_strict([source], terms_root(tmp_path), "mixed", subband_terms(tmp_path))

    assert findings(report, category, rule)
    assert not findings(report, "blocking_findings", "ACR_NOT_WHITELISTED")
    assert any(item["evidence"] == "SB3" for item in findings(report, "blocking_findings", "ACR_UNDEFINED"))


def test_numbered_definition_preserves_order_and_scope(tmp_path: Path) -> None:
    source = write(
        tmp_path / "paper.md",
        "# 摘要\n\nSB3。\n\n# 正文\n\nSB2。\n六个子带（SB1–SB6）。SB3。\n",
    )
    report = run_strict([source], terms_root(tmp_path), "zh", subband_terms(tmp_path))

    undefined = findings(report, "blocking_findings", "ACR_UNDEFINED")
    assert [(item["evidence"], item["line"]) for item in undefined] == [("SB2", 7)]
    separate = findings(report, "safe_findings", "ACR_SCOPE_REDEFINITION")
    assert [(item["evidence"], item["scope"]) for item in separate] == [("SB3", "abstract")]


def test_only_explicitly_marked_models_and_names_skip_definition(tmp_path: Path) -> None:
    project = write(
        tmp_path / "术语.md",
        "| 中文 | 英文 | 缩写 |\n|---|---|---|\n"
        "| 【型号】功率计 | power meter | PM5 |\n"
        "| 【专有名称】示例产品 | example product | XPT |\n"
        "| 功率计型号 | meter model | PM6 |\n",
    )
    source = write(tmp_path / "paper.md", "采用 **PM5 功率计**和示例产品（XPT）。PM6、PM7。\n")
    report = run_strict([source], terms_root(tmp_path), "zh", project)

    assert report["counts"]["total"] == 2
    assert [item["evidence"] for item in findings(report, "blocking_findings", "ACR_UNDEFINED")] == ["PM6"]
    assert [item["evidence"] for item in findings(report, "blocking_findings", "ACR_NOT_WHITELISTED")] == ["PM7"]


def test_ascii_boundaries_exact_case_and_explicit_plural_variants(tmp_path: Path) -> None:
    vocab = terms_root(tmp_path)
    source = write(
        tmp_path / "paper.md",
        "采用QAM调制，qSNR、eMBB、dc、DC、QAMs 均按表中写法使用。\n",
    )

    report = run_strict([source], vocab, language="mixed")

    assert not findings(report, "blocking_findings", "ACR_NOT_WHITELISTED")
    assert findings(report, "blocking_findings", "ACR_UNDEFINED")


def test_units_standards_chemistry_s_parameters_and_roman_contexts(tmp_path: Path) -> None:
    vocab = terms_root(tmp_path)
    source = write(
        tmp_path / "paper.md",
        "IEEE Std 802.11ad, ITU-R P.676, 110 GHz, 2 dBm, 20 GSa/s, 16-QAM, 20 GiB, 128 KiB, 5-GiB, CO2, S21, Section II.\n",
    )

    report = run_strict([source], vocab)

    assert not report["blocking_findings"]
    assert not report["unresolved"]


@pytest.mark.parametrize(
    ("language", "body", "heading", "caption"),
    [
        ("zh", "载频为 X GHz，增益为 X dB，误码率为 X，效率为 X%。", "误码率", "图 3 载频为 X GHz 时的误码率。"),
        ("en", "At X GHz, the gain is X dB, the error rate is X, and the efficiency is X%.",
         "Error rate", "Fig. 3. Error rate at X GHz."),
    ],
)
def test_single_x_in_experimental_drafts_is_not_an_acronym(
    tmp_path: Path, language: str, body: str, heading: str, caption: str
) -> None:
    source = write(tmp_path / "paper.md", f"{body}\n\n| {heading} |\n|---|\n| X |\n\n{caption}\n")

    report = run_strict([source], terms_root(tmp_path), language)

    assert not report["blocking_findings"]
    assert not report["unresolved"]
    assert any(scope["kind"] == "caption" for scope in report["scopes"])


@pytest.mark.parametrize(("language", "sentence"), [("zh", "增益为 {} dB。"), ("en", "The gain is {} dB.")])
@pytest.mark.parametrize("token", ["XX", "TBD"])
def test_long_placeholders_in_numeric_positions_are_blocked(
    tmp_path: Path, language: str, sentence: str, token: str
) -> None:
    source = write(tmp_path / "paper.md", sentence.format(token) + "\n")

    report = run_strict([source], terms_root(tmp_path), language)

    assert report["status"] == "blocked"
    assert any(token in item["evidence"] for item in findings(report, "blocking_findings", "ACR_NOT_WHITELISTED"))


def test_competitive_numeric_and_roman_counterexamples_are_blocked(tmp_path: Path) -> None:
    vocab = terms_root(tmp_path)
    source = write(tmp_path / "paper.md", "OFDM-IM-16, 16-ABC, and isolated IV.\n")

    report = run_strict([source], vocab)
    blocked = findings(report, "blocking_findings", "ACR_NOT_WHITELISTED")

    blocked_tokens = {item["evidence"].split()[0].rstrip(",.;:") for item in blocked}
    assert blocked_tokens >= {"OFDM-IM-16", "16-ABC", "IV"}


def test_equipment_models_require_context_or_review(tmp_path: Path) -> None:
    vocab = terms_root(tmp_path)
    source = write(tmp_path / "paper.md", "Keysight M8195A generated the waveform. M8195A was later referenced.\n")

    report = run_strict([source], vocab)

    assert findings(report, "review_candidates", "ACR_MODEL_REVIEW")
    assert not any("Keysight M8195A" in str(item["evidence"]) for item in report["blocking_findings"])


def test_funding_identifiers_are_not_reviewed_as_equipment_models(tmp_path: Path) -> None:
    vocab = terms_root(tmp_path)
    source = write(
        tmp_path / "funding.md",
        "Funding: supported under Grants 62575058, U24A20227, and 62471109.\n"
        "Grant 2023YFB3207800 and project No. 2026A1515010217.\n"
        "资助项目：国家自然科学基金（2025ZYD0150）。\n",
    )

    report = run_strict([source], vocab, language="mixed")

    assert not findings(report, "review_candidates", "ACR_MODEL_REVIEW")
    assert not findings(report, "blocking_findings", "ACR_NOT_WHITELISTED")


def test_standalone_bold_chinese_headings_split_abstract_and_backmatter(
    tmp_path: Path,
) -> None:
    vocab = terms_root(tmp_path)
    source = write(
        tmp_path / "paper.md",
        "**摘要**\n\nA new signal metric (NSM) is introduced.\n\n"
        "**关键词**\n\nNSM; QAM\n\n"
        "# 引言\n\nThe main text uses a separate metric (MTX).\n\n"
        "**参考文献**\n\nExternal acronym (EXT).\n",
    )

    report = run_strict([source], vocab, language="mixed")

    blocked = report["blocking_findings"]
    scopes = {(item["id"], item["kind"]) for item in report["scopes"]}
    assert ("abstract", "abstract") in scopes
    assert ("body", "body") in scopes
    assert any(item["evidence"].startswith("NSM") and item["scope"] == "abstract" for item in blocked)
    assert any(item["evidence"].startswith("MTX") and item["scope"] == "body" for item in blocked)
    assert not any(item["evidence"].startswith(("QAM", "EXT")) for item in blocked)


def test_hyphenated_lowercase_compounds_check_the_acronym_component(tmp_path: Path) -> None:
    vocab = terms_root(tmp_path)
    source = write(
        tmp_path / "compounds.md",
        "Analog-to-digital converter (ADC)-aware pre-ADC capture was used.\n"
        "Block error rate (BLER) was evaluated with target-BLER thresholds.\n"
        "Runs M0-M6 and M1-M4 were compared.\n",
    )

    report = run_strict([source], vocab)

    assert not findings(report, "blocking_findings", "ACR_NOT_WHITELISTED")
    assert not findings(report, "blocking_findings", "ACR_UNDEFINED")
    assert not findings(report, "review_candidates", "ACR_MODEL_REVIEW")


def test_chinese_caption_and_backmatter_scopes_are_separated(tmp_path: Path) -> None:
    vocab = terms_root(tmp_path)
    source = write(
        tmp_path / "paper.md",
        "# 摘要\n\n误码率（BER）低于阈值。\n\n# 结果\n\n正文结果。\n\n图 1(a)：误码率（BER）随功率变化。\n\n# 关键词\n\nBER; QAM\n\n# 参考文献\n\nUnknown Acronym (UA).\n",
    )

    report = run_strict([source], vocab, language="zh")

    scopes = {(item["id"], item["kind"]) for item in report["scopes"]}
    assert any(kind == "caption" for _, kind in scopes)
    assert not any(item["evidence"] == "UA" for item in report["blocking_findings"])


def test_latex_expansion_order_and_external_or_unlinked_inputs(tmp_path: Path) -> None:
    vocab = terms_root(tmp_path)
    main = write(
        tmp_path / "main.tex",
        "\\begin{document}\nbit error rate (BER).\\input{sections/sec1} BER.\\input{missing}\n\\end{document}\n",
    )
    section = write(tmp_path / "sections" / "sec1.tex", "BER was below the limit.\\input{nested}\n")
    nested = write(tmp_path / "sections" / "nested.tex", "BER remained stable.\n")
    unlinked = write(tmp_path / "orphan.tex", "OFDM was used.\n")

    report = run_strict([main, section, nested, unlinked], vocab)

    assert not findings(report, "blocking_findings", "ACR_UNDEFINED")
    assert findings(report, "unresolved", "LATEX_EXTERNAL_FILE")
    assert findings(report, "unresolved", "LATEX_INPUT_UNLINKED")


def test_latex_include_cycle_is_a_parse_error(tmp_path: Path) -> None:
    vocab = terms_root(tmp_path)
    main = write(tmp_path / "main.tex", "\\begin{document}\\input{section}\\end{document}\n")
    section = write(tmp_path / "section.tex", "\\input{main}\n")

    report = run_strict([main, section], vocab)

    assert report["status"] == "parse_error"
    assert report["error"]["code"] == "latex_input_cycle"
    assert report["counts"]["total"] == 0


def test_unexpected_value_error_is_reported_as_structure_parse_failure(
    tmp_path: Path, monkeypatch
) -> None:
    vocab = terms_root(tmp_path)
    source = write(tmp_path / "paper.md", "A valid input.\n")

    def fail_to_parse(_: Path) -> audit.StrictDocument:
        raise ValueError("unexpected parser structure")

    monkeypatch.setattr(audit, "read_strict_document", fail_to_parse)
    report = run_strict([source], vocab)

    assert report["status"] == "parse_error"
    assert report["error"]["code"] == "structure_parse_failed"


def test_latex_acronym_macros_validate_declaration_and_first_use(tmp_path: Path) -> None:
    vocab = terms_root(tmp_path)
    source = write(
        tmp_path / "macro.tex",
        """\\newacronym[plural=BERs]{ber}{BER}{bit error rate}
\\begin{document}
\\ac{ber} was measured. Later \\acs{ber} decreased.
\\end{document}
""",
    )

    report = run_strict([source], vocab)

    assert not findings(report, "blocking_findings", "ACR_NOT_WHITELISTED")
    assert not findings(report, "unresolved", "ACR_MACRO_UNRESOLVED")


def test_declare_acronym_braced_properties_and_unknown_macro_keys(tmp_path: Path) -> None:
    vocab = terms_root(tmp_path)
    source = write(
        tmp_path / "declare.tex",
        """\\DeclareAcronym{ber}{short={BER}, long={bit error rate}, tag={test}}
\\begin{document}
\\gls{ber} and \\gls{missing}.
\\end{document}
""",
    )

    report = run_strict([source], vocab)

    assert findings(report, "unresolved", "ACR_MACRO_UNRESOLVED")


def test_mixed_mode_runs_english_checks_only_on_english_paragraphs(tmp_path: Path) -> None:
    vocab = terms_root(tmp_path)
    source = write(
        tmp_path / "mixed.md",
        "中文段落使用 BER。\n\nIt should be noted that the BER was measured.\n",
    )

    report = run_strict([source], vocab, language="mixed")

    assert findings(report, "review_candidates", "LANG_DEFENSIVE_OR_META")
    assert not findings(report, "blocking_findings", "ACR_NOT_WHITELISTED")


def test_cli_schema_switch_and_exit_codes(tmp_path: Path) -> None:
    vocab = terms_root(tmp_path)
    source = write(tmp_path / "paper.md", "Unapproved Metric (UM) is reported.\n")
    result = subprocess.run(
        [
            sys.executable, "-B", "-X", "utf8", str(SCRIPT_PATH),
            "--input", str(source), "--language", "en", "--strict-acronyms",
            "--vocab-root", str(vocab), "--format", "json",
        ],
        check=False,
        capture_output=True,
        text=True,
        encoding="utf-8",
    )

    assert result.returncode == 3
    report = json.loads(result.stdout)
    assert report["schema_version"] == "2.0"
    assert report["status"] == "blocked"


def test_project_terms_override_conflict_is_applied_before_scan(tmp_path: Path) -> None:
    vocab = terms_root(tmp_path)
    project = write(
        tmp_path / "project" / "术语.md",
        """<!-- overrides: 最大比合并 -> 索引调制 -->

| 中文 | 英文 | 缩写 |
|---|---|---|
| 索引调制 | index modulation | IQ-MRC |
""",
    )
    source = write(tmp_path / "paper.md", "index modulation (IQ-MRC) was used.\n")

    report = run_strict([source], vocab, project_terms=project)

    assert not findings(report, "blocking_findings", "ACR_NOT_WHITELISTED")
    assert not findings(report, "blocking_findings", "ACR_EXPANSION_MISMATCH")


def test_simulated_draft_and_final_cli(tmp_path, capsys):
    source = write(tmp_path / "draft.md", """# Results
> Highlighted values are simulated. Replace them with measured results before submission.

<mark>0.02%</mark> of the samples failed.
![Figure 1. Signal power at <mark>two</mark> test points.](fig_v02_sim.pdf){width=85mm}

## Simulated Data Sources (Delete Before Submission)
NSM
## 模拟数据来源（投稿前删除）
XYZ
""")
    assert audit.main(["--input", str(source), "--strict-acronyms"]) in (0, 1)
    daily = json.loads(capsys.readouterr().out)
    assert not daily["blocking_findings"]
    assert audit.main(["--input", str(source), "--final"]) == 3
    final = json.loads(capsys.readouterr().out)
    assert final.keys() == daily.keys() and final["schema_version"] == "2.0"
    assert {f["rule_id"] for f in final["blocking_findings"]} == {
        "SIM_DATA_RESIDUAL", "SIM_NOTE_RESIDUAL", "SIM_FIGURE_RESIDUAL",
    }
    assert audit.sentence_words("a<mark>1</mark>") == ("a1",)
    assert len(audit.mask_inline_markup("<mark>2</mark>", markdown=True)) == 14


@pytest.mark.parametrize("snippet,rule", [
    ("## Simulated Data Sources (Delete Before Submission)\r\n", "SIM_NOTE"),
    ("## 模拟数据来源（投稿前删除）\r\n", "SIM_NOTE"),
    ("<mark>", "SIM_DATA"), ("</mark>", "SIM_DATA"),
    (r"\DeclareRobustCommand{\simval}[1]{#1}", "SIM_DATA"),
    ("> 带底色数值为模拟数据，投稿前须用实测结果替换并删除本行。", "SIM_NOTE"),
    ("% SIM-DATA-NOTE: source", "SIM_NOTE"),
    ("![a][id]\n[id]: figs/a_sim.png", "SIM_FIGURE"),
    ('<img alt="a" src="a_sim.svg">', "SIM_FIGURE"),
    (r"\includegraphics[width=3cm]{figs/a_sim}", "SIM_FIGURE"),
    ("TEMP-FIG", "TEMP_PLACEHOLDER"), ("TEMP-REF-RESERVE", "TEMP_PLACEHOLDER"),
    ("TEMP-BIO-RESERVE", "TEMP_PLACEHOLDER"), (r"\reserve{1}", "TEMP_PLACEHOLDER"),
])
def test_final_checks_raw_inputs(tmp_path, snippet, rule):
    main = write(tmp_path / "paper.md", "See Section X.\n![plot](data_simulation.pdf)\n")
    extra = write(tmp_path / "extra.tex", snippet)
    report = audit.audit_strict_paths([main, extra], "en", terms_root(tmp_path), None, final=True)
    assert findings(report, "blocking_findings", rule + "_RESIDUAL")[0]["path"] == str(extra)


def test_final_keeps_external_file_unresolved(tmp_path):
    main = write(tmp_path / "paper.tex", r"\input{missing}" "\n" r"\includegraphics{plot_simulation.pdf}")
    report = audit.audit_strict_paths([main], "en", terms_root(tmp_path), None, final=True)
    assert findings(report, "unresolved", "LATEX_EXTERNAL_FILE")
    assert not report["blocking_findings"]

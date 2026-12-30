"""Synthetic cases only. Compile in pytest's temporary directory."""
import importlib.util
import json
from pathlib import Path
import shutil
import subprocess
import sys

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "measure_paper_layout.py"
spec = importlib.util.spec_from_file_location("paper_layout", SCRIPT)
layout = importlib.util.module_from_spec(spec)
spec.loader.exec_module(layout)


def run(*args):
    return json.loads(subprocess.check_output(
        [sys.executable, "-B", "-X", "utf8", "-S", SCRIPT, *args], encoding="utf-8"))


def test_markdown_without_site_packages(tmp_path):
    draft = tmp_path / "draft.md"
    draft.write_text(r"""# A title
## Summary
We test this. 摘要
## 1. Introduction
This works [@some-key; @other]. $\alpha + b$ <!-- hidden -->
Figure 12 shows the effect.
图 3 显示变化。
[Two words](https://example.org) https://example.org
## Setup
Two groups.
### Settings
More detail.
$$
x = y + z
$$
## Figure legends
Figure 12(a). First
Figure 12(b). Second panel
**图 3** 接收机
Table IV. Conditions
A | B
---|---
no | words
## Supplementary Information
Figure S1. Hidden
Table S2. Hidden
""", encoding="utf-8")
    data = run("text", "--input", draft, "--abstract-sections", "Summary",
               "--methods-sections", "Setup", "--include", "abstract,main,methods",
               "--max-words", "12", "--max-combined", "2", "--max-tables", "1")
    assert data["zones"] == {"abstract": {"words": 3, "han": 2}, "main": {"words": 8, "han": 5},
                             "methods": {"words": 4, "han": 0}, "captions": {"words": 4, "han": 3}}
    assert data["total"] == {"words": 15, "han": 7}
    assert data["over_by"] == {"words": 3, "combined": 1, "tables": 0}
    assert data["displays"]["main"] == dict(figures=2, tables=1, combined=3)
    assert data["displays"]["supplement"] == dict(figures=1, tables=1, combined=2)


def test_tex_sections_and_outer_floats(tmp_path):
    draft = tmp_path / "main.tex"
    draft.write_text(r"""\documentclass{article}
\title{Do not count}
\begin{document}
\begin{abstract}One sentence.\end{abstract}
\section{Methods}A group.\input{detail}
\section{Results}We \emph{tested} this \cite{private-key}. % ignored
\begin{align*}a=b\end{align*}
\begin{figure*}
\begin{subfigure}{.5\linewidth}\caption{Panel one}\end{subfigure}
\begin{subfigure}{.5\linewidth}\caption{Panel two}\end{subfigure}
\caption[Short]{Overall \textbf{comparison}.}
\end{figure*}
\begin{figure*}\ContinuedFloat\caption{Repeated}\end{figure*}
\begin{table}\caption{Results}\begin{tabular}{cc}Cell&Cell\end{tabular}\end{table}
\begin{thebibliography}{99}\bibitem{key}Hidden title.\end{thebibliography}
\section*{Supplementary material}
\begin{figure}\caption{Other}\end{figure}
\end{document}""", encoding="utf-8")
    (tmp_path / "detail.tex").write_text(r"\subsection{Detail}Another group \(a=b\).", encoding="utf-8")
    d = run("text", "--input", draft, "--main-sections", "Methods", "--include", "main,captions")
    assert [d["zones"][z]["words"] for z in layout.ZONES] == [2, 7, 0, 3]
    assert d["total"]["words"] == 10
    summary = subprocess.check_output([sys.executable, "-B", "-X", "utf8", "-S", SCRIPT,
                                       "text", "--input", draft, "--pretty"], encoding="utf-8")
    assert "Zone\tWords\tHan" in summary and "Section\tWords" in summary
    assert d["displays"]["main"]["combined"] == 2
    assert d["displays"]["supplement"]["figures"] == 1
    assert d["float_sizes"][0]["columns"] == 2
    assert sum(s["formulas"] for s in d["sections"]) == 2


def test_log_wrap_and_bibtex():
    msg = "LaTeX Warning: Citation '" + "a"*47 + "' undefined on input line 8."
    log = msg[:79] + "\n" + msg[79:] + r"""
! Undefined control sequence.
LaTeX Warning: Reference 'a' undefined on input line 10.
LaTeX Warning: There were undefined references.
LaTeX Warning: Label 'b' multiply defined.
Overfull \hbox (10.0pt too wide) in paragraph
Overfull \hbox (11.5pt too wide) in paragraph
"""
    assert layout.diagnostics(log, 'Warning--I didn\'t find a database entry for "a"') == dict(
        errors=1, undefined=3, duplicate_labels=1, overfull=2, over_10pt=1,
        log_present=True, blg_present=True)


def test_aux_pages_and_roman_tables():
    starts, loc = layout.aux_info(r"""
\@writefile{toc}{\contentsline {section}{\numberline {I}Setup}{2}{}}
\@writefile{toc}{\contentsline {section}{Appendix A}{5}{}}
\@writefile{toc}{\contentsline {section}{References}{6}{}}
\@writefile{toc}{\contentsline {section}{Biographies}{7}{}}
\@writefile{lot}{\contentsline {table}{\numberline {XIV}{Text}}{8}{}}
\@writefile{lof}{\contentsline {figure}{\numberline {12}{Text}}{9}{}}
""")
    assert starts == dict(main=2, appendix=5, references=6, biographies=7)
    assert loc == {("table", "XIV"): 8, ("figure", "12"): 9}


def test_pdf_without_tex(tmp_path):
    fitz = pytest.importorskip("fitz")
    path = tmp_path / "test.pdf"
    with fitz.open() as doc:
        first = doc.new_page()
        first.insert_text((40, 95), "See Fig. 12 and Table XIV for a comparison.")
        first.insert_text((40, 240), "REFERENCES")
        first.insert_text((40, 300), "TABLE 11")
        first.insert_text((40, 720), "Copyright IEEE")
        last = doc.new_page()
        last.insert_text((40, 25), "Journal header")
        last.insert_text((40, 115), "TEMP-FIG 12")
        last.insert_text((40, 155), "Fig. 12. Caption")
        last.insert_text((305, 215), "TABLE XIV")
        last.insert_text((40, 825), "2")
        doc.save(path)
    report = layout.pdf_report(path, columns=2)
    assert report["pages"] == 2 and report["body_end"] == 1
    assert report["starts"]["references"] == 1
    assert report["possible_float_pages"] == [2]
    assert all(f["after_references"] for f in report["floats"])
    assert [f["first_mention"] for f in report["floats"]] == [None, 1, 1]
    assert all(c["remaining"] > .7 for c in report["last_columns"])
    assert report["text"] is None and not report["diagnostics"]["log_present"]


def test_short_caption_of_double_column_float(tmp_path):
    fitz = pytest.importorskip("fitz")
    path = tmp_path / "test.pdf"
    tex = path.with_suffix(".tex")
    tex.write_text(r"""\section{Results}Some text.
\begin{figure*}\rule{0pt}{7.5cm}\caption{Wide.}\end{figure*}""", encoding="utf-8")
    with fitz.open() as doc:
        doc.new_page().insert_text((40, 95), "Some text.")
        last = doc.new_page()
        last.insert_text((270, 380), "TEMP-FIG 1")
        last.insert_text((40, 400), "Fig. 1. Wide.")
        doc.save(path)
    report = layout.pdf_report(path, tex, columns=2)
    left, right = report["last_columns"]
    assert left == right and 0 < left["remaining"] < 1
    assert report["estimates"]["prose_pages"] == 1
    assert report["floats"][0]["first_mention"] is None


@pytest.mark.skipif(not shutil.which("pdflatex"), reason="pdflatex unavailable")
def test_compile_and_measure_reserve(tmp_path):
    fitz = pytest.importorskip("fitz")
    path = tmp_path / "main.tex"
    path.write_text(r"""\documentclass[twocolumn]{article}
\newcommand{\reserve}[1]{\par\noindent\rule{0pt}{#1\baselineskip}%
\pdfsavepos\write16{RESERVE:\thepage,\the\pdflastxpos,\the\pdflastypos}\par}
\begin{document}
\typeout{LAYOUT:\the\dimexpr1in+\voffset+\topmargin+\headheight+\headsep\relax,\the\textheight,2}
\section{Introduction}
A short test.
\section*{References}
\reserve{3}% TEMP-REF-RESERVE
\reserve{5}% TEMP-BIO-RESERVE
\end{document}
""", encoding="utf-8")
    cn = tmp_path / "draft.md"
    cn.write_text("## 引言\n简短测试。", encoding="utf-8")
    subprocess.run(["pdflatex", "-halt-on-error", "-interaction=nonstopmode", path.name],
                   cwd=tmp_path, capture_output=True, check=True, timeout=45)
    report = layout.pdf_report(path.with_suffix(".pdf"), path, cn)
    assert report["pages"] == 1 and report["geometry"] == "log"
    assert report["starts"]["references"] == 1
    assert report["estimates"]["reserves"] == {"REF": 1, "BIO": 1}
    assert report["estimates"]["positions_recorded"] == 2
    assert report["estimates"]["han_per_word"] == pytest.approx(4/3, abs=.001)
    assert report["last_columns"][1]["remaining"] == 1
    with fitz.open(path.with_suffix(".pdf")) as doc:
        end = doc[0].search_for("References")[0].y1
        assert report["last_columns"][0]["bottom_pt"] > end + 80


@pytest.mark.parametrize("note,title", [
    ("带底色数值为模拟数据，投稿前须用实测结果替换并删除本行。", "模拟数据来源（投稿前删除）"),
    ("Highlighted values are simulated. Replace them with measured results before submission.",
     "Simulated Data Sources (Delete Before Submission)"),
])
def test_simulated_notes_and_figure_sizes(note, title):
    source = f"""# Draft
> {note}

## Results
At <mark>−29.8</mark> we see <mark>0.02%</mark> loss.
![Figure 1. Signal at <mark>two</mark> points](fig_v02_sim.pdf){{width=85mm}}
## {title}
Figure 2. Ignore this
### Estimates
假设 some words
## Methods
One step.
"""
    report = layout.text_report(source)
    assert report["zones"]["main"] == dict(words=4, han=0)
    assert report["zones"]["captions"]["words"] == 4
    assert report["zones"]["methods"]["words"] == 2
    assert report["displays"]["main"]["figures"] == 1
    assert layout.count("See ![plot](a_sim.png){width=3cm} here.")["words"] == 3

    tex = r"{\def\LTcaptype{none} \begin{longtable}{lr}Loss & \simval{2}\\\end{longtable}}"
    assert layout.text_report(tex, tex=True)["total"]["words"] == 0

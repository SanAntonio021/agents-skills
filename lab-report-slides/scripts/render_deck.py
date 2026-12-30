#!/usr/bin/env python3
"""Create editable reports; daily mode skips LibreOffice compatibility rendering."""

from __future__ import annotations

import argparse
import base64
import copy
import hashlib
import html
import io
import json
import math
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unicodedata
import uuid
from pathlib import Path
from typing import Any, NamedTuple
from contextlib import contextmanager
from contextvars import ContextVar

if __name__ == "__main__":
    sys.dont_write_bytecode = True

from runtime_config import load_config, emit_json, atomic_write_json

from PIL import Image
from pptx import Presentation
from pptx.dml.color import RGBColor
from pptx.enum.shapes import MSO_SHAPE
from pptx.enum.text import MSO_ANCHOR, MSO_AUTO_SIZE, PP_ALIGN
from pptx.oxml.xmlchemy import OxmlElement
from pptx.util import Inches, Pt


SLIDE_WIDTH = 1600
SLIDE_HEIGHT = 900
FONT = "Microsoft YaHei"
INK = "263344"
PRIMARY_BLUE = "0B3041"
BLUE = "4472C4"
MUTED = "64748B"
BORDER_LIGHT = "CBD5E1"
BORDER_HEADER = "B4C6E7"
HIGHLIGHT_FILL = "E8F1FB"
ARCHETYPES = frozenset({"figure", "dual-figure", "table", "two-column"})
PROFILE_PATH = Path(__file__).resolve().parents[1] / "references/template-profile.json"
FONT_STEPS = (8, 9, 10, 10.5, 11, 12, 14, 16, 18, 20, 22, 24, 26, 28, 32, 36, 40, 44, 48, 54, 60, 66, 72, 80, 88, 96)
WORK_ROOT = ContextVar("lab_report_work_root", default=None)


class DeckValidationError(ValueError):
    def __init__(self, message: str, *, slide: int | None = None, rule: str = "validation"):
        super().__init__(message)
        self.slide = slide
        self.rule = rule


class TableOrphanWrapError(ValueError):
    """Raised under strict table planning when a cell still ends with an orphan wrap."""


def display_width(text: str) -> int:
    return sum(2 if unicodedata.east_asian_width(c) in {"W", "F"} else 1 for c in str(text))


def has_colon_prefix_label(text: str) -> str | None:
    """Detect structured short CJK prefix labels (e.g. '表贴降本：...') while sparing ratios, times, standards, and ASCII keys."""
    cleaned = str(text).strip()
    list_prefix_re = re.compile(
        r"^(?:"
        r"[•·▪▸]\s*"
        r"|(?:[-]|(?<!\*)\*(?!\*))\s+"
        r"|(?:\*\*)?[（(【\[]\d+[)）】\]][.、]?(?:\*\*)?(?![：:])\s*"
        r"|(?:\*\*)?\d+(?:[.)、](?:\*\*)?|\*\*[.)、])(?![：:])\s*"
        r")"
    )
    while True:
        next_cleaned = list_prefix_re.sub("", cleaned).strip()
        if next_cleaned == cleaned:
            break
        cleaned = next_cleaned
    if not cleaned:
        return None
    structured = re.match(r"^(?:\*\*([^*\n]{1,14})\*\*|[【\[]([^】\]\n]{1,14})[】\]])\s*[：:]\s*\S", cleaned)
    if structured:
        return (structured.group(1) or structured.group(2)).strip()
    for idx, ch in enumerate(cleaned):
        if ch not in {"：", ":"}:
            continue
        if 0 < idx < len(cleaned) - 1 and cleaned[idx - 1].isdigit() and cleaned[idx + 1].isdigit():
            continue
        if (
            ch == ":"
            and 0 < idx < len(cleaned) - 1
            and cleaned[idx - 1].isascii()
            and cleaned[idx - 1].isalnum()
            and cleaned[idx + 1].isascii()
            and cleaned[idx + 1].isalnum()
        ):
            continue
        tail = cleaned[idx + 1 :]
        if not tail.strip():
            return None
        if ch == ":" and not (
            tail[0].isspace()
            or unicodedata.east_asian_width(tail[0]) in {"W", "F"}
            or "\u4e00" <= tail[0] <= "\u9fff"
        ):
            continue
        head = cleaned[:idx].strip().strip("*").strip()
        if (
            1 <= len(head) <= 10
            and re.search(r"[\u4e00-\u9fff]", head)
            and not re.search(r"[，。；！？,.;!?（）()]", head)
        ):
            return head
        return None
    return None


def single_line_fits(text: str, width: float, height: float, size: float, *, capacity_factor: float = 1.0) -> bool:
    raw = str(text)
    if width <= 0 or height <= 0 or size <= 0 or any(c in raw for c in "\r\n\v\f\u2028\u2029"):
        return False
    # 1 CJK char = 2 display units = 1.0 * (size / 72) in; capacity_factor=0.9 reserves 10% single-line margin.
    capacity = max(1.0, width * 72.0 / size * 2.0 * capacity_factor)
    return display_width(raw) <= capacity and (size * 1.25) / 72.0 <= height


def project_title_fits(project: str, topic: str, project_size: float, width: float, *, capacity_factor: float = 1.0) -> bool:
    if width <= 0 or project_size <= 0 or any(c in str(project) + str(topic) for c in "\r\n\v\f\u2028\u2029"):
        return False
    sub_size = topic_font_size(project_size)
    needed_in = (display_width(project) * project_size + display_width("   " + topic) * sub_size) / (72.0 * 2.0 * capacity_factor)
    return needed_in <= width


def _caption_segments(text: str) -> list[str]:
    raw = str(text or "")
    if not raw.strip():
        return []
    return [seg.strip(" \t") for seg in re.split(r"\r\n|[\r\n\v\f\u2028\u2029]", raw)]


def _caption_line_count(text: str, width: float, size: float, *, capacity_factor: float = 0.9) -> int:
    segments = _caption_segments(text)
    if not segments:
        return 0
    capacity = max(1.0, width * 72.0 / size * 1.65 * capacity_factor)
    return sum(max(1, math.ceil(display_width(seg) / capacity)) for seg in segments)


def caption_fits(text: str, width: float, height: float, size: float, *, capacity_factor: float = 0.9, max_lines: int = 2) -> bool:
    if width <= 0 or height <= 0 or size <= 0:
        return False
    lines = _caption_line_count(text, width, size, capacity_factor=capacity_factor)
    if lines == 0:
        return True
    return lines <= max_lines and (lines * size * 1.28) / 72.0 <= height


def topic_font_size(project_size: float) -> float:
    """Two smaller PowerPoint font-size stops, not two points."""
    smaller = [size for size in FONT_STEPS if size < project_size]
    if len(smaller) < 2 or smaller[-2] < 12:
        raise ValueError("Project title needs two smaller readable font-size stops")
    return smaller[-2]


def project_title(content):
    """Keep legacy title-only decks and the final shared next-steps page."""
    if content.get("type") == "next_steps":
        return None
    project = content.get("project")
    if project is None:
        return None
    topic = content.get("title")
    if not isinstance(project, str) or not project.strip() or not isinstance(topic, str) or not topic.strip():
        raise ValueError("Project titles require nonempty project and title strings")
    if any(c in project + topic for c in "\r\n\t\v\f\u2028\u2029"):
        raise ValueError("Project and topic must stay on one title line")
    return project.strip(), topic.strip()


def choose_stem(output_dir: Path, requested: str) -> str:
    if not requested.strip() or requested in {".", ".."} or any(char in requested for char in '<>:"/\\|?*'):
        raise ValueError("base-name must be a file name, without a directory")
    pattern = re.compile(rf"^{re.escape(requested)}(?:_v(\d+))?(?:\.(?:pptx|pdf|html|manifest\.json|reserve)|_\d+\.png)$", re.IGNORECASE)
    existing = []
    for path in output_dir.iterdir() if output_dir.exists() else []:
        match = pattern.match(path.name)
        if match:
            existing.append(int(match.group(1) or 1))
    return requested if not existing else f"{requested}_v{max(existing) + 1}"


@contextmanager
def reserve_stem(output_dir: Path, requested: str):
    while True:
        stem = choose_stem(output_dir, requested)
        reservation = output_dir / f"{stem}.reserve"
        try:
            with reservation.open("x", encoding="utf-8"):
                pass
            break
        except FileExistsError:
            continue
    try:
        yield stem
    finally:
        reservation.unlink(missing_ok=True)


def text_rows(block: dict[str, Any]) -> list[tuple[str, bool]]:
    rows = []
    heading = block.get("heading") or block.get("title")
    if heading:
        rows.append((str(heading), True))
    if block.get("type", block.get("kind")) == "metric":
        rows.append((f"{block.get('value', '')}  {block.get('label', '')}".strip(), True))
    else:
        for line in str(block.get("text") or block.get("body") or "").splitlines():
            line = line.strip()
            if line:
                rows.append((line[2:] if line.startswith(("- ", "* ")) else line, False))
    return rows


def slide_text_rows(content):
    """Keep overview emphasis within each editable paragraph."""
    rows, prefixes = [], []
    overview = content.get("type") == "overview"
    for block in content["blocks"]:
        if block["type"] in {"image", "table"}:
            continue
        for text, bold in text_rows(block):
            rows.append((text, bold))
            prefix = block.get("bold_prefix", "") if overview else ""
            if overview and not prefix:
                match = re.match(r"^\d+[.、]\s*.*?(?:：|(?<!\d):)", text)
                prefix = match.group(0) if match else ""
            prefixes.append(prefix)
    return rows, prefixes


def text_size(rows: list[tuple[str, bool]], width: float, height: float, maximum: float,
              paragraph_spacing=8, *, capacity_factor: float = 1.0, minimum: float = 18) -> float:
    if maximum <= 0:
        raise ValueError("Font size must be positive")
    standard = (40, 36, 32, 28, 26, 24, 22, 20, 19, 18, 17.5, 16, 15, 14)
    if capacity_factor == 1.0 and minimum == 18:
        candidates = sorted({maximum, *(size for size in (40, 36, 32, 28, 24, 22, 20, 18) if size <= maximum)}, reverse=True)
    else:
        candidates = sorted({maximum, *(size for size in standard if minimum <= size <= maximum)}, reverse=True)
        candidates = [size for size in candidates if size >= minimum]
    for size in candidates:
        capacity = max(1.0, width * 72.0 / size * 1.65 * capacity_factor)
        lines = sum(max(1, math.ceil(display_width(text) / capacity)) for text, _ in rows)
        if (lines * size * 1.3 + max(0, len(rows) - 1) * paragraph_spacing) / 72.0 <= height:
            return size
    raise ValueError("Slide text does not fit at a readable size; shorten it or split the slide")


_NBSP_UNIT_RE = re.compile(
    r"(?<=\d) (?=(?:Gbit/s|GBaud|dBFS|Gbps|Gb/s|Mbps|Mb/s|GS/s|MS/s|kS/s|GSPS|MSPS|bits?|"
    r"dBm|dBc|dBi|GHz|MHz|kHz|GBd|dB|Hz|ms|us|μs|ns|ps|fs|km|cm|mm|mW|kW|GB|MB|KB|mA|kg|W|V)(?![A-Za-z0-9]))"
)


def _add_run(paragraph, value, font, size, bold, color):
    props = paragraph._p.get_or_add_pPr()
    props.set("eaLnBrk", "1")
    props.set("hangingPunct", "1")
    run = paragraph.add_run()
    run.text = _NBSP_UNIT_RE.sub("\u00a0", str(value))
    run.font.name = font  # python-pptx writes the single a:latin element.
    run.font.size = Pt(size)
    run.font.bold = bold
    run.font.color.rgb = RGBColor.from_string(color)
    rpr = run._r.get_or_add_rPr()
    rpr.set("lang", "zh-CN")
    rpr.set("altLang", "en-US")
    for tag in ("a:ea", "a:cs"):
        face = OxmlElement(tag)
        rpr.remove_all(tag)
        face.set("typeface", font)
        rpr.insert_element_before(face, "a:sym", "a:hlinkClick", "a:hlinkMouseOver", "a:rtl", "a:extLst")


def add_text(slide, rows, x, y, width, height, size=20, color=INK, *, fit=False,
             font=FONT, centered=False, paragraph_spacing=8, bold_prefixes=None,
             capacity_factor: float = 1.0, minimum: float = 18):
    if not rows:
        return
    if fit:
        size = text_size(rows, width, height, size, paragraph_spacing,
                         capacity_factor=capacity_factor, minimum=minimum)
    box = slide.shapes.add_textbox(Inches(x), Inches(y), Inches(width), Inches(height))
    frame = box.text_frame
    frame.word_wrap = True
    frame.margin_left = frame.margin_right = frame.margin_top = frame.margin_bottom = 0
    frame.vertical_anchor = MSO_ANCHOR.MIDDLE if centered else MSO_ANCHOR.TOP
    for index, (text, bold) in enumerate(rows):
        paragraph = frame.paragraphs[0] if index == 0 else frame.add_paragraph()
        paragraph.space_before = Pt(0)
        paragraph.space_after = Pt(paragraph_spacing if index < len(rows) - 1 else 0)
        paragraph.line_spacing = 1.15
        if centered:
            paragraph.alignment = PP_ALIGN.CENTER
        prefix = bold_prefixes[index] if bold_prefixes else ""
        segments = [(text, bold)]
        if prefix and text.startswith(prefix):
            segments = [(prefix, True), (text[len(prefix):], False)]
        for value, weight in segments:
            if not value:
                continue
            _add_run(paragraph, value, font, size, weight, color)
    return box


def add_project_title(slide, project, topic, spec, size, font):
    box = add_text(slide, [(project, True)], *spec["box"], size, spec["color"], font=font)
    box.text_frame.word_wrap = False
    box.text_frame.auto_size = MSO_AUTO_SIZE.NONE
    _add_run(box.text_frame.paragraphs[0], "   " + topic, font, topic_font_size(size), False, spec["color"])
    return box


def _svg_runtime_available() -> tuple[str | None, str]:
    node = shutil.which("node")
    bundled = Path.home() / ".cache/codex-runtimes/codex-primary-runtime/dependencies/node/node_modules/sharp"
    sharp = os.environ.get("SHARP_MODULE") or (str(bundled) if bundled.is_dir() else "sharp")
    return node, sharp


def raster_bytes(path: Path) -> bytes:
    if path.suffix.lower() == ".svg":
        node, sharp = _svg_runtime_available()
        if not node:
            raise ValueError("SVG input requires the existing Node.js/sharp runtime or a PNG export")
        completed = subprocess.run(
            [
                node,
                "-e",
                "require(process.argv[1])(process.argv[2],{density:180}).png().toBuffer().then(b=>process.stdout.write(b)).catch(e=>{console.error(e.message);process.exit(1)})",
                sharp,
                str(path),
            ],
            capture_output=True,
            timeout=45,
        )
        if completed.returncode or not completed.stdout.startswith(b"\x89PNG"):
            raise ValueError(f"Cannot render SVG image: {path.name}")
        return completed.stdout
    with Image.open(path) as image:
        image.seek(0)
        image.load()
        image.thumbnail((3200, 3200), Image.Resampling.LANCZOS)
        buffer = io.BytesIO()
        image.convert("RGBA" if "A" in image.getbands() else "RGB").save(buffer, format="PNG")
        return buffer.getvalue()


def _parse_svg_length(raw_value: str | None) -> float | None:
    if not raw_value:
        return None
    match = re.match(r"^\s*([+-]?(?:\d+\.?\d*|\.\d+))\s*(?:px|pt)?\s*$", raw_value, re.IGNORECASE)
    if not match:
        return None
    value = float(match.group(1))
    return value if math.isfinite(value) and value > 0 else None


def _image_dimensions(path: Path, *, verify_svg_render: bool = False) -> tuple[int, int]:
    if path.suffix.lower() == ".svg":
        import xml.etree.ElementTree as XmlET
        try:
            root = XmlET.fromstring(path.read_bytes())
        except Exception as exc:
            raise ValueError(f"Invalid SVG XML: {path.name}") from exc
        if root.tag not in {"{http://www.w3.org/2000/svg}svg", "svg"}:
            raise ValueError(f"SVG root element with http://www.w3.org/2000/svg namespace expected: {path.name}")
        dims: tuple[int, int] | None = None
        view_box = root.get("viewBox") or root.get("viewbox")
        if view_box:
            parts = [p for p in re.split(r"[\s,]+", view_box.strip()) if p]
            if len(parts) == 4:
                try:
                    _, _, w, h = (float(p) for p in parts)
                except ValueError as exc:
                    raise ValueError(f"Invalid SVG viewBox in {path.name}") from exc
                if math.isfinite(w) and math.isfinite(h) and w > 0 and h > 0:
                    dims = (max(1, round(w)), max(1, round(h)))
        if dims is None:
            w_val = _parse_svg_length(root.get("width"))
            h_val = _parse_svg_length(root.get("height"))
            if w_val is not None and h_val is not None:
                dims = (max(1, round(w_val)), max(1, round(h_val)))
        node, sharp = _svg_runtime_available()
        can_run_sharp = bool(node and (os.environ.get("SHARP_MODULE") or Path(sharp).is_dir()))
        if dims is None or (verify_svg_render and can_run_sharp):
            data = raster_bytes(path)
            with Image.open(io.BytesIO(data)) as image:
                image.load()
                if dims is None:
                    dims = image.size
        return dims
    try:
        with Image.open(path) as image:
            image.load()
            width, height = image.size
    except Exception as exc:
        raise ValueError(f"Unreadable or truncated image file: {path.name}") from exc
    if width <= 0 or height <= 0:
        raise ValueError(f"Image has non-positive dimensions: {path.name}")
    return width, height


def add_image(slide, block, data, x, y, width, height, caption_size=18, caption_space=0.4,
              font=FONT, *, caption_position="bottom"):
    segments = _caption_segments(str(block.get("caption") or ""))
    has_caption = bool(segments)
    caption_height = caption_space if has_caption else 0.0
    gap = 0.04 if has_caption else 0.0
    image_height = height - caption_height - (gap if caption_position == "top" else 0.0)
    img_y = y + caption_height + gap if (has_caption and caption_position == "top") else y
    with Image.open(io.BytesIO(data)) as image:
        scale = min(width / image.width, image_height / image.height)
        actual_width, actual_height = image.width * scale, image.height * scale
    picture = slide.shapes.add_picture(io.BytesIO(data), Inches(x + (width - actual_width) / 2),
                                       Inches(img_y + (image_height - actual_height) / 2),
                                       width=Inches(actual_width), height=Inches(actual_height))
    picture.name = f"Research image: {Path(block['path']).name}"
    if has_caption:
        if caption_position == "top":
            add_text(slide, [(seg, True) for seg in segments], x, y, width, caption_height,
                     caption_size, PRIMARY_BLUE, font=font, centered=True, paragraph_spacing=0)
        else:
            add_text(slide, [(seg, False) for seg in segments], x, y + image_height + 0.04, width, caption_height - 0.04,
                     caption_size, INK, font=font, centered=True, paragraph_spacing=0)


def validate_table(block):
    headers, rows = block.get("headers"), block.get("rows")
    if (not isinstance(headers, list) or not headers
            or any(not isinstance(header, str) or not header.strip() for header in headers)):
        raise ValueError("A table requires nonempty text headers")
    if (not isinstance(rows, list) or not rows
            or any(not isinstance(row, list) or len(row) != len(headers) for row in rows)):
        raise ValueError("A table requires nonempty rows with one cell per header")
    for row in [headers, *rows]:
        for value in row:
            text = str(value)
            if (type(value) not in (str, int, float)
                    or (isinstance(value, float) and not math.isfinite(value))
                    or (text and text.splitlines() != [text])):
                raise ValueError("Table cells require single-line text or finite numbers")
    highlight_rows = block.get("highlight_rows")
    if highlight_rows is not None:
        if (
            not isinstance(highlight_rows, list)
            or any(not isinstance(i, int) or isinstance(i, bool) or not 0 <= i < len(rows) for i in highlight_rows)
        ):
            raise ValueError("highlight_rows must be a list of 0-based data row indices")


def proportional_column_shares(rows: list[list[Any]]) -> list[float]:
    n = len(rows[0])
    if n <= 0:
        raise ValueError("Table must have at least one column")
    if n == 1:
        return [1.0]
    headers = rows[0]
    body_rows = rows[1:]
    weights = []
    for col in range(n):
        header_w = display_width(str(headers[col])) * 1.12
        body_w = 0.0
        for row in body_rows:
            dw = float(display_width(str(row[col])))
            eff = dw if dw <= 28.0 else 28.0 + (dw - 28.0) * 0.55
            body_w = max(body_w, eff)
        weights.append(max(4.0, header_w, body_w))
    low = min(0.12, 0.60 / n)
    base_high = 0.72 if n == 2 else (0.60 if n == 3 else 0.50)
    high = max(base_high, 1.0 / n + 0.05)
    lo_a, hi_a = 0.0, high / min(weights)
    for _ in range(64):
        mid = (lo_a + hi_a) / 2.0
        total = sum(min(high, max(low, mid * w)) for w in weights)
        if total < 1.0:
            lo_a = mid
        else:
            hi_a = mid
    shares = [min(high, max(low, hi_a * w)) for w in weights]
    unclamped = [idx for idx, val in enumerate(shares) if low + 1e-9 < val < high - 1e-9]
    anchor = unclamped[-1] if unclamped else max(range(n), key=lambda idx: shares[idx])
    quantized = [0.0] * n
    other_sum = 0.0
    for idx, val in enumerate(shares):
        if idx == anchor:
            continue
        q = (1.0 + val) - 1.0
        quantized[idx] = q
        other_sum += q
    quantized[anchor] = 1.0 - other_sum
    return quantized


_NO_LINE_END = frozenset("（【《「『〈〔([")
_CJK_NO_LINE_START = frozenset("）】》」』〉〕，。、；：！？～")
_ASCII_NO_LINE_START = frozenset(".,;:!?)]}%‰")


def _normalize_table_cell_text(value: Any) -> str:
    return _NBSP_UNIT_RE.sub("\u00a0", str(value))


def _visual_em_width(text: str) -> float:
    """Estimate rendered width in em units for Microsoft YaHei / mixed CJK-ASCII text."""
    total = 0.0
    for ch in str(text):
        if unicodedata.east_asian_width(ch) in {"W", "F"}:
            total += 1.00
        elif ch in " \u00a0":
            total += 0.28
        elif ch in ".,;:'|!ilI()[]/\\-":
            total += 0.34
        elif ch.isupper() or ch in "%@&":
            total += 0.68
        elif ch.isdigit() or ch in "+=–—−~":
            total += 0.59
        else:
            total += 0.52
    return total


def _tokenize_for_wrap(text: str) -> list[tuple[str, bool]]:
    """Split normalized cell text into breakable East Asian / ASCII tokens with leading-space flags."""
    tokens: list[tuple[str, bool]] = []
    ascii_buf: list[str] = []
    pending_prefix = ""
    pending_space = False

    def flush_ascii() -> None:
        nonlocal pending_prefix, pending_space
        if ascii_buf:
            tokens.append((pending_prefix + "".join(ascii_buf), pending_space))
            ascii_buf.clear()
            pending_prefix = ""
            pending_space = False

    for ch in _normalize_table_cell_text(text):
        if ch == " ":
            flush_ascii()
            if tokens or pending_prefix:
                pending_space = True
            continue
        if ch in _NO_LINE_END:
            flush_ascii()
            pending_prefix += ch
            continue
        if ch in _CJK_NO_LINE_START:
            if ascii_buf:
                ascii_buf.append(ch)
                flush_ascii()
            elif tokens and not pending_space and not pending_prefix:
                prev_tok, prev_sp = tokens[-1]
                tokens[-1] = (prev_tok + ch, prev_sp)
            else:
                tokens.append((pending_prefix + ch, pending_space))
                pending_prefix = ""
                pending_space = False
            continue
        if ch in _ASCII_NO_LINE_START:
            if ascii_buf:
                ascii_buf.append(ch)
            elif tokens and not pending_space and not pending_prefix:
                prev_tok, prev_sp = tokens[-1]
                tokens[-1] = (prev_tok + ch, prev_sp)
            else:
                ascii_buf.append(ch)
            continue
        if unicodedata.east_asian_width(ch) in {"W", "F"}:
            flush_ascii()
            tokens.append((pending_prefix + ch, pending_space))
            pending_prefix = ""
            pending_space = False
        else:
            ascii_buf.append(ch)
    flush_ascii()
    if pending_prefix:
        tokens.append((pending_prefix, pending_space))
    return tokens


def _wrap_table_cell(text: str, usable_em: float, bold_mult: float) -> list[tuple[str, float]]:
    """Simulate greedy East Asian + ASCII line wrapping for a table cell."""
    tokens = _tokenize_for_wrap(text)
    if not tokens:
        return [("", 0.0)]
    cap = max(1.0, usable_em)
    space_em = 0.28 * bold_mult
    lines: list[tuple[str, float]] = []
    cur_text = ""
    cur_em = 0.0
    for tok, has_space in tokens:
        tok_em = _visual_em_width(tok) * bold_mult
        if not cur_text:
            if tok_em <= cap + 1e-9:
                cur_text, cur_em = tok, tok_em
            else:
                # Hard-break an overlong unbreakable token across lines.
                rem_text, rem_em = tok, tok_em
                while rem_em > cap + 1e-9:
                    lines.append((rem_text, cap))
                    rem_em -= cap
                cur_text, cur_em = rem_text, rem_em
            continue
        add_em = (space_em if has_space else 0.0) + tok_em
        if cur_em + add_em <= cap + 1e-9:
            cur_text += (" " if has_space else "") + tok
            cur_em += add_em
        else:
            lines.append((cur_text, cur_em))
            if tok_em <= cap + 1e-9:
                cur_text, cur_em = tok, tok_em
            else:
                rem_text, rem_em = tok, tok_em
                while rem_em > cap + 1e-9:
                    lines.append((rem_text, cap))
                    rem_em -= cap
                cur_text, cur_em = rem_text, rem_em
    if cur_text or not lines:
        lines.append((cur_text, cur_em))
    return lines


def _is_orphan_tail(last_text: str, last_em: float) -> bool:
    """True when the final wrapped line holds only a lone character, lone punctuation, or tiny unit."""
    cleaned = last_text.strip()
    if not cleaned:
        return False
    core = "".join(
        ch for ch in cleaned
        if not ch.isspace() and not unicodedata.category(ch).startswith("P")
    )
    return len(core) <= 1 or last_em <= 1.35


def _analyze_table_layout(
    all_rows: list[list[Any]],
    col_widths: list[float],
    size: float,
    padding_x: float,
    padding_y: float,
    highlight_set: set[int],
    *,
    allow_short_wrap: bool,
) -> tuple[bool, list[float], list[tuple[int, int, str, str]], int, int]:
    """Evaluate fit, row heights, orphan wraps, and wrapped headers/short cells for candidate widths."""
    row_heights: list[float] = []
    orphans: list[tuple[int, int, str, str]] = []
    wrapped_headers = 0
    wrapped_short = 0
    for row_idx, values in enumerate(all_rows):
        max_lines = 1
        is_bold = row_idx == 0 or (row_idx - 1) in highlight_set
        bold_factor = 0.90 if is_bold else 1.0
        bold_mult = 1.06 if is_bold else 1.02
        for col_idx, value in enumerate(values):
            text = _normalize_table_cell_text(value)
            dw = display_width(text)
            usable_w = max(0.15, col_widths[col_idx] - 2 * padding_x)
            cap = max(1.0, usable_w * 72.0 / size * 1.65 * 0.9 * bold_factor)
            lines = max(1, math.ceil(dw / cap))
            usable_em = max(1.0, (usable_w - 0.04) * 72.0 / size)
            wrapped = _wrap_table_cell(text, usable_em, bold_mult)
            wrap_lines = len(wrapped)
            eff_lines = max(lines, wrap_lines) if not allow_short_wrap else max(lines, min(wrap_lines, 3))
            limit = 2 if (allow_short_wrap or (row_idx > 0 and dw > 30)) else 1
            if eff_lines > limit:
                return False, [], [], wrapped_headers, wrapped_short
            if wrap_lines > 1:
                if row_idx == 0:
                    wrapped_headers += 1
                elif dw <= 24:
                    wrapped_short += 1
                last_text, last_em = wrapped[-1]
                if _is_orphan_tail(last_text, last_em):
                    orphans.append((row_idx, col_idx, text, last_text.strip()))
            max_lines = max(max_lines, max(lines, wrap_lines))
        min_h = 0.42 if row_idx == 0 else 0.38
        needed_h = max(min_h, (max_lines * size * 1.28) / 72.0 + 2 * padding_y + 0.04)
        row_heights.append(needed_h)
    return True, row_heights, orphans, wrapped_headers, wrapped_short


def _column_safe_floor(
    all_rows: list[list[Any]],
    col_idx: int,
    cur_w: float,
    size: float,
    padding_x: float,
    highlight_set: set[int],
    low_w: float,
    min_single_w: float,
) -> float:
    """Smallest width for col_idx that keeps all 1-line cells on 1 line and all 2-line cells within 2 lines."""
    all_single = True
    floor = min_single_w
    for r_idx, values in enumerate(all_rows):
        text = _normalize_table_cell_text(values[col_idx])
        is_bold = r_idx == 0 or (r_idx - 1) in highlight_set
        bold_factor = 0.90 if is_bold else 1.0
        bold_mult = 1.06 if is_bold else 1.02
        cell_em = _visual_em_width(text) * bold_mult
        need_1line = (cell_em * size) / 72.0 + 2 * padding_x + 0.06
        if need_1line <= cur_w + 1e-9:
            floor = max(floor, need_1line)
        else:
            all_single = False
            em_2line = (cell_em / 1.80) * size / 72.0 + 2 * padding_x + 0.06
            cap_2line = (display_width(text) / (2.0 * 1.65 * 0.9 * bold_factor)) * size / 72.0 + 2 * padding_x + 0.04
            floor = max(floor, low_w, em_2line, cap_2line)
    if all_single:
        return min(cur_w, floor)
    floor = min(cur_w, max(low_w, floor))

    def fits_two_lines(test_w: float) -> bool:
        usable_w = max(0.15, test_w - 2 * padding_x)
        usable_em = max(1.0, (usable_w - 0.04) * 72.0 / size)
        for r_idx, values in enumerate(all_rows):
            text = _normalize_table_cell_text(values[col_idx])
            is_bold = r_idx == 0 or (r_idx - 1) in highlight_set
            bold_mult = 1.06 if is_bold else 1.02
            if len(_wrap_table_cell(text, usable_em, bold_mult)) > 2:
                return False
        return True

    if not fits_two_lines(floor):
        lo, hi = floor, cur_w
        if not fits_two_lines(hi):
            return cur_w
        for _ in range(12):
            mid = (lo + hi) / 2.0
            if fits_two_lines(mid):
                hi = mid
            else:
                lo = mid
        floor = hi
    return min(cur_w, floor)


def _conserve_widths(widths: list[float], total_w: float) -> list[float]:
    drift = total_w - sum(widths)
    if abs(drift) > 0.0:
        anchor = max(range(len(widths)), key=lambda idx: widths[idx])
        widths[anchor] += drift
    return widths


def _rebalance_table_widths(
    all_rows: list[list[Any]],
    base_widths: list[float],
    size: float,
    padding_x: float,
    padding_y: float,
    highlight_set: set[int],
    low_w: float,
    high_w: float,
    *,
    allow_short_wrap: bool = True,
) -> list[float]:
    """Rebalance column widths using both 1-line and 2-line budget slack to eliminate orphan wraps."""
    n = len(base_widths)
    if n <= 1:
        return list(base_widths)
    total_w = sum(base_widths)
    min_single_w = min(low_w, 0.085 * total_w) if n >= 4 else low_w

    widths = list(base_widths)
    receivers: list[tuple[int, float]] = []
    receiver_cols: set[int] = set()
    for c_idx in range(n):
        usable_w = max(0.15, widths[c_idx] - 2 * padding_x)
        usable_em = max(1.0, (usable_w - 0.04) * 72.0 / size)
        target_1line = 0.0
        for r_idx, values in enumerate(all_rows):
            text = _normalize_table_cell_text(values[c_idx])
            is_bold = r_idx == 0 or (r_idx - 1) in highlight_set
            bold_mult = 1.06 if is_bold else 1.02
            wrapped = _wrap_table_cell(text, usable_em, bold_mult)
            if len(wrapped) <= 1:
                continue
            need_1line = (_visual_em_width(text) * bold_mult * size) / 72.0 + 2 * padding_x + 0.06
            is_short = (r_idx == 0) or (display_width(text) <= 24)
            is_orphan_2line = len(wrapped) == 2 and _is_orphan_tail(wrapped[-1][0], wrapped[-1][1])
            if is_short or (is_orphan_2line and (need_1line - widths[c_idx]) <= 1.25):
                target_1line = max(target_1line, need_1line)
        if target_1line > widths[c_idx] and widths[c_idx] < high_w - 1e-6:
            deficit = min(high_w - widths[c_idx], target_1line - widths[c_idx])
            if 0.0 < deficit <= 1.40:
                receivers.append((c_idx, deficit))
                receiver_cols.add(c_idx)

    # Pass 1: transfer width from single-line slack first, then 2-line safe-budget slack.
    if receivers:
        tier1_donors: list[tuple[int, float]] = []
        tier2_donors: list[tuple[int, float]] = []
        for c_idx in range(n):
            if c_idx in receiver_cols:
                continue
            all_single = True
            for r_idx, values in enumerate(all_rows):
                text = _normalize_table_cell_text(values[c_idx])
                bold_mult = 1.06 if (r_idx == 0 or (r_idx - 1) in highlight_set) else 1.02
                need_1line = (_visual_em_width(text) * bold_mult * size) / 72.0 + 2 * padding_x + 0.06
                if need_1line > widths[c_idx] + 1e-9:
                    all_single = False
                    break
            floor = _column_safe_floor(
                all_rows, c_idx, widths[c_idx], size, padding_x, highlight_set, low_w, min_single_w
            )
            spare = widths[c_idx] - floor
            if spare > 0.02:
                (tier1_donors if all_single else tier2_donors).append((c_idx, spare))

        total_t1 = sum(sp for _, sp in tier1_donors)
        total_t2 = sum(sp for _, sp in tier2_donors)
        total_spare = total_t1 + total_t2
        if total_spare > 1e-9:
            receivers.sort(key=lambda item: item[1])
            grants: dict[int, float] = {}
            used = 0.0
            for c_idx, deficit in receivers:
                if used + deficit <= total_spare + 1e-9:
                    grants[c_idx] = deficit
                    used += deficit
            if used > 1e-9:
                candidate = list(widths)
                for c_idx, grant in grants.items():
                    candidate[c_idx] += grant
                use_t1 = min(used, total_t1)
                use_t2 = max(0.0, used - use_t1)
                if use_t1 > 1e-9 and total_t1 > 1e-9:
                    for c_idx, spare in tier1_donors:
                        candidate[c_idx] -= use_t1 * (spare / total_t1)
                if use_t2 > 1e-9 and total_t2 > 1e-9:
                    for c_idx, spare in tier2_donors:
                        candidate[c_idx] -= use_t2 * (spare / total_t2)
                candidate = _conserve_widths(candidate, total_w)
                base_eval = _analyze_table_layout(
                    all_rows, widths, size, padding_x, padding_y, highlight_set, allow_short_wrap=allow_short_wrap
                )
                cand_eval = _analyze_table_layout(
                    all_rows, candidate, size, padding_x, padding_y, highlight_set, allow_short_wrap=allow_short_wrap
                )
                if cand_eval[0] and (
                    not base_eval[0]
                    or (len(cand_eval[2]), cand_eval[3], cand_eval[4])
                    <= (len(base_eval[2]), base_eval[3], base_eval[4])
                ):
                    widths = candidate

    # Pass 2: nudge any remaining 2-line orphan column (shrink within 2-line budget or slightly widen).
    for _ in range(n):
        cur_eval = _analyze_table_layout(
            all_rows, widths, size, padding_x, padding_y, highlight_set, allow_short_wrap=allow_short_wrap
        )
        if not cur_eval[0] or not cur_eval[2]:
            break
        cur_score = (len(cur_eval[2]), cur_eval[3], cur_eval[4])
        orphan_cols = sorted({c_idx for _, c_idx, _, _ in cur_eval[2]})
        floors = [
            _column_safe_floor(all_rows, c, widths[c], size, padding_x, highlight_set, low_w, min_single_w)
            for c in range(n)
        ]
        best_widths = None
        best_score = cur_score
        for c_idx in orphan_cols:
            for delta in (0.15, 0.25, 0.35, 0.50):
                # Narrow c_idx within its 2-line floor so more characters move onto line 2.
                if widths[c_idx] - delta >= floors[c_idx] - 1e-9:
                    for other in range(n):
                        if other == c_idx or widths[other] + delta > high_w + 1e-9:
                            continue
                        trial = list(widths)
                        trial[c_idx] -= delta
                        trial[other] += delta
                        trial = _conserve_widths(trial, total_w)
                        ev = _analyze_table_layout(
                            all_rows, trial, size, padding_x, padding_y, highlight_set, allow_short_wrap=allow_short_wrap
                        )
                        if ev[0]:
                            sc = (len(ev[2]), ev[3], ev[4])
                            if sc < best_score:
                                best_score, best_widths = sc, trial
                # Widen c_idx slightly using another column's safe slack.
                if widths[c_idx] + delta <= high_w + 1e-9:
                    for other in range(n):
                        if other == c_idx or widths[other] - delta < floors[other] - 1e-9:
                            continue
                        trial = list(widths)
                        trial[c_idx] += delta
                        trial[other] -= delta
                        trial = _conserve_widths(trial, total_w)
                        ev = _analyze_table_layout(
                            all_rows, trial, size, padding_x, padding_y, highlight_set, allow_short_wrap=allow_short_wrap
                        )
                        if ev[0]:
                            sc = (len(ev[2]), ev[3], ev[4])
                            if sc < best_score:
                                best_score, best_widths = sc, trial
        if best_widths is None:
            break
        widths = best_widths
    return widths


def plan_table(block: dict[str, Any], area: list[float] | tuple[float, ...], requested_size: float = 16,
               *, strict_density: bool = False) -> tuple[float, list[float], list[float]]:
    all_rows = [block["headers"], *block["rows"]]
    _, _, width, height = area
    req = float(requested_size)
    if req <= 0:
        raise ValueError("Table font size must be positive")
    if strict_density and req < 14.0:
        raise ValueError(f"Table font size ({req:g} pt) is below 14 pt minimum")
    min_size = 14.0 if strict_density else min(12.0, req)
    shares = proportional_column_shares(all_rows)
    base_widths = [width * share for share in shares]
    n_cols = len(all_rows[0])
    low_w = min(0.12, 0.60 / n_cols) * width
    base_high = 0.72 if n_cols == 2 else (0.60 if n_cols == 3 else 0.50)
    high_w = max(base_high, 1.0 / n_cols + 0.05) * width
    padding_x, padding_y = 0.08, 0.05
    highlight_set = set(block.get("highlight_rows") or [])
    candidates = sorted({req, *(s for s in (18.0, 16.0, 15.0, 14.0, 13.0, 12.0) if min_size <= s <= req)}, reverse=True)
    best_overall: tuple[
        tuple[int, int, int, float],
        float,
        list[float],
        list[float],
        list[tuple[int, int, str, str]],
    ] | None = None
    for allow_short_wrap in (False, True):
        best_pass: tuple[
            tuple[int, int, int, float],
            float,
            list[float],
            list[float],
            list[tuple[int, int, str, str]],
        ] | None = None
        for size in candidates:
            if size < min_size:
                continue
            col_widths = _rebalance_table_widths(
                all_rows,
                base_widths,
                size,
                padding_x,
                padding_y,
                highlight_set,
                low_w,
                high_w,
                allow_short_wrap=allow_short_wrap,
            )
            fits, row_heights, orphans, wrapped_headers, wrapped_short = _analyze_table_layout(
                all_rows,
                col_widths,
                size,
                padding_x,
                padding_y,
                highlight_set,
                allow_short_wrap=allow_short_wrap,
            )
            if fits and sum(row_heights) <= height + 1e-6:
                spare = max(0.0, height - sum(row_heights))
                bonus = min(0.10, spare / len(row_heights))
                final_heights = [max(h, min(0.76, h + bonus)) for h in row_heights]
                score = (len(orphans), wrapped_headers, wrapped_short, -size)
                if best_pass is None or score < best_pass[0]:
                    best_pass = (score, size, col_widths, final_heights, orphans)
                if best_overall is None or score < best_overall[0]:
                    best_overall = (score, size, col_widths, final_heights, orphans)
                if len(orphans) == 0 and wrapped_headers == 0 and wrapped_short == 0:
                    return size, col_widths, final_heights
        if best_pass is not None and len(best_pass[4]) == 0:
            return best_pass[1], best_pass[2], best_pass[3]
    if best_overall is not None:
        _, size, col_widths, final_heights, orphans = best_overall
        if strict_density and orphans:
            details = "; ".join(
                f"{'header col ' + str(c + 1) if r == 0 else f'row {r}, col {c + 1}'} '{txt}' -> '{tail}'"
                for r, c, txt, tail in orphans[:3]
            )
            raise TableOrphanWrapError(
                f"Table cell has an orphan wrap at >= {min_size:g} pt ({details}); "
                "shorten the cell, split the table, or move secondary details to speaker_notes"
            )
        return size, col_widths, final_heights
    raise ValueError(
        f"Table text does not fit within 2 lines per cell at >= {min_size:g} pt; "
        "shorten cells, move secondary columns to speaker_notes, or split the table"
    )


def _set_cell_borders(cell, color_hex: str, width_emu: int = 9525) -> None:
    tc_pr = cell._tc.get_or_add_tcPr()
    for border_tag in ("a:lnL", "a:lnR", "a:lnT", "a:lnB"):
        existing = tc_pr.find(border_tag, tc_pr.nsmap)
        if existing is not None:
            tc_pr.remove(existing)
    for pos, border_tag in enumerate(("a:lnL", "a:lnR", "a:lnT", "a:lnB")):
        ln = OxmlElement(border_tag)
        ln.set("w", str(width_emu))
        ln.set("cap", "flat")
        ln.set("cmpd", "sng")
        ln.set("algn", "ctr")
        solid = OxmlElement("a:solidFill")
        srgb = OxmlElement("a:srgbClr")
        srgb.set("val", color_hex)
        solid.append(srgb)
        ln.append(solid)
        tc_pr.insert(pos, ln)


def add_table(slide, block, area, font, size=16, *, strict_density=False, planned=None):
    all_rows = [block["headers"], *block["rows"]]
    x, y, width, height = area
    final_size, col_widths, row_heights = planned or plan_table(block, area, size, strict_density=strict_density)
    target_width_emu = int(Inches(width))
    raw_total = sum(col_widths) or width
    col_emus = [max(1, round(target_width_emu * (col_w / raw_total))) for col_w in col_widths]
    anchor_col = max(range(len(col_emus)), key=lambda idx: col_emus[idx])
    col_emus[anchor_col] += target_width_emu - sum(col_emus)
    row_emus = [int(Inches(row_h)) for row_h in row_heights]
    table_height_emu = sum(row_emus)
    padding_x, padding_y = 0.08, 0.05
    highlight_set = set(block.get("highlight_rows") or [])
    table_shape = slide.shapes.add_table(
        len(all_rows),
        len(all_rows[0]),
        int(Inches(x)),
        int(Inches(y)) + max(0, (int(Inches(height)) - table_height_emu) // 2),
        target_width_emu,
        table_height_emu,
    )
    table_shape.width = target_width_emu
    table_shape.height = table_height_emu
    table = table_shape.table
    for col_idx, col_emu in enumerate(col_emus):
        table.columns[col_idx].width = col_emu
    for row_idx, row_emu in enumerate(row_emus):
        table.rows[row_idx].height = row_emu
    for row_index, values in enumerate(all_rows):
        header = row_index == 0
        highlighted = (not header) and ((row_index - 1) in highlight_set)
        border_color = BORDER_HEADER if header else BORDER_LIGHT
        fill_color = BLUE if header else (HIGHLIGHT_FILL if highlighted else ("F8FAFC" if row_index % 2 else "FFFFFF"))
        text_color = "FFFFFF" if header else (PRIMARY_BLUE if highlighted else INK)
        for column_index, value in enumerate(values):
            cell = table.cell(row_index, column_index)
            cell.margin_left = cell.margin_right = Inches(padding_x)
            cell.margin_top = cell.margin_bottom = Inches(padding_y)
            cell.vertical_anchor = MSO_ANCHOR.MIDDLE
            _set_cell_borders(cell, border_color)
            cell.fill.solid()
            cell.fill.fore_color.rgb = RGBColor.from_string(fill_color)
            cell.text_frame.word_wrap = True
            paragraph = cell.text_frame.paragraphs[0]
            paragraph.alignment = PP_ALIGN.LEFT if column_index == 0 and not header else PP_ALIGN.CENTER
            paragraph.space_before = paragraph.space_after = Pt(0)
            paragraph.line_spacing = 1.12
            _add_run(paragraph, value, font, final_size, header or highlighted, text_color)


_OVERVIEW_X = (0.40, 6.83)
_OVERVIEW_TOP, _OVERVIEW_WIDTH, _OVERVIEW_HEIGHT = 1.05, 6.10, 6.22
_OVERVIEW_BANNER_HEIGHT = 0.42
_OVERVIEW_BANNER_PAD_X = 0.14
_OVERVIEW_BANNER_GAP = 6
_OVERVIEW_BANNER_RADIUS = 0.22
_OVERVIEW_STYLES = (
    (PRIMARY_BLUE, "E2EEF5", "A8C4D8"),
    ("124E42", "E2F2EC", "A3CFC0"),
    ("7A431D", "FAEBDC", "DFBA96"),
    ("2E3A6E", "E7EAF7", "B4BDE0"),
)
_OVERVIEW_SPACING = 1.05
_GROUP_GAP = 12


class _OverviewRow(NamedTuple):
    text: str
    size: int
    color: str
    after: int
    indent: float = 0
    before: int = 0

    @property
    def bold(self):
        return not self.indent

    def lines(self):
        usable_em = (_OVERVIEW_WIDTH - self.indent) * 72 * 0.9 / self.size
        return len(_wrap_table_cell(self.text, usable_em, 1.05 if self.bold else 1.0))


class _OverviewGroupPlan(NamedTuple):
    title: str
    color: str
    fill: str
    border: str
    banner_top: float
    items_top: float
    items_height: float
    rows: list[_OverviewRow]


def _validate_overview_groups(slide, slide_no, *, strict):
    def invalid(message, rule="overview_groups"):
        raise DeckValidationError(f"Slide {slide_no}: {message}", slide=slide_no, rule=rule)

    def single(value, field):
        if not isinstance(value, str) or not value.strip() or value.splitlines() != [value] or "\t" in value:
            invalid(f"{field} must be a nonempty single paragraph")
        return value.strip()

    excluded = {"overview_items", "blocks", "body", "columns", "archetype", "summary", "subtitle", "project"}
    conflicts = excluded.intersection(slide)
    if slide.get("type") != "overview" or conflicts:
        invalid(f"overview_groups requires type=overview without conflicting fields: {sorted(conflicts)}")
    chapter = slide.get("section") or slide.get("kicker")
    if chapter and chapter != slide.get("title"):
        invalid("A separate section or kicker would create a summary strip over the overview")
    number = slide.get("overview_start_index", 1)
    if isinstance(number, bool) or not isinstance(number, int) or number < 1:
        invalid("overview_start_index must be a positive integer")
    groups = slide["overview_groups"]
    if not isinstance(groups, list) or len(groups) < (2 if number == 1 else 1):
        invalid("Provide at least two groups on the first overview or one on a continuation")
    banner_usable_em = (_OVERVIEW_WIDTH - _OVERVIEW_BANNER_PAD_X * 2) * 72 * 0.9 / 18
    for group in groups:
        if not isinstance(group, dict) or "column" in group:
            invalid("Each group requires a title and items; columns are assigned automatically")
        title = single(group.get("title"), "group title")
        if len(_wrap_table_cell(title, banner_usable_em, 1.05)) > 1:
            invalid(f"Group title '{title}' must fit one line at 18 pt")
        items = group.get("items")
        if not isinstance(items, list) or not items:
            invalid(f"Group '{title}' requires a nonempty list of items")
        for item in items:
            if not isinstance(item, dict):
                invalid("Each item requires lead and text")
            lead = single(item.get("lead"), "lead")
            detail = single(item.get("text"), "text")
            if _OverviewRow(f"{number}  {lead}", 16, PRIMARY_BLUE, 2).lines() > 1:
                invalid(f"Item {number} heading must fit one line at 16 pt")
            if strict and display_width(detail) > 120:
                invalid(f"Item {number} exceeds display width 120; 删重复分句或移入 speaker_notes，禁止缩写标准专业术语",
                        "overview_item_length")
            number += 1


def _plan_overview(content, slide_no):
    """Use the same editable banners and item textboxes for sizing and drawing, splitting only between groups."""
    banner_pt = _OVERVIEW_BANNER_HEIGHT * 72 + _OVERVIEW_BANNER_GAP
    for size in (16, 14):
        groups, heights = [], []
        number = content.get("overview_start_index", 1)
        for i, group in enumerate(content["overview_groups"]):
            style = _OVERVIEW_STYLES[i % len(_OVERVIEW_STYLES)]
            rows = []
            for j, item in enumerate(group["items"]):
                rows.append(_OverviewRow(f"{number}  {item['lead'].strip()}", 16, PRIMARY_BLUE, 2))
                gap = 10 if j + 1 < len(group["items"]) else 0
                rows.append(_OverviewRow(item["text"].strip(), size, INK, gap, indent=0.28))
                number += 1
            items_pt = sum(r.lines() * 1.32 * _OVERVIEW_SPACING * r.size + r.after for r in rows)
            groups.append((group["title"].strip(), style, rows, items_pt))
            heights.append(banner_pt + items_pt)

        def height(values):
            return sum(values) + max(0, len(values) - 1) * _GROUP_GAP

        split = min(range(1, len(groups)), default=1,
                    key=lambda k: abs(height(heights[:k]) - height(heights[k:])))
        columns = []
        overflow = []
        for name, parts, sizes in (("左栏", groups[:split], heights[:split]),
                                   ("右栏", groups[split:], heights[split:])):
            if height(sizes) > _OVERVIEW_HEIGHT * 72:
                overflow.append(name + " " + "、".join(part[0] for part in parts))
            y = _OVERVIEW_TOP
            col_plans = []
            for idx_in_col, (title, style, rows, items_pt) in enumerate(parts):
                if idx_in_col:
                    y += _GROUP_GAP / 72.0
                items_top = y + _OVERVIEW_BANNER_HEIGHT + _OVERVIEW_BANNER_GAP / 72.0
                items_h = items_pt / 72.0
                col_plans.append(_OverviewGroupPlan(
                    title=title,
                    color=style[0],
                    fill=style[1],
                    border=style[2],
                    banner_top=y,
                    items_top=items_top,
                    items_height=items_h,
                    rows=rows,
                ))
                y = items_top + items_h
            columns.append(col_plans)
        if not overflow:
            return columns
    raise DeckValidationError(f"Slide {slide_no}: {' / '.join(overflow)} 超出栏高，请按子主题拆组或按组拆续页",
                              slide=slide_no, rule="overview_overflow")


def _add_overview(slide, columns, font):
    divider = slide.shapes.add_shape(MSO_SHAPE.RECTANGLE, Inches(6.655 - 0.015 / 2), Inches(_OVERVIEW_TOP),
                                     Inches(0.015), Inches(_OVERVIEW_HEIGHT))
    divider.fill.solid()
    divider.fill.fore_color.rgb = RGBColor.from_string(BORDER_LIGHT)
    divider.line.fill.background()
    divider.shadow.inherit = False
    for x, group_plans in zip(_OVERVIEW_X, columns):
        for plan in group_plans:
            banner = slide.shapes.add_shape(
                MSO_SHAPE.ROUNDED_RECTANGLE,
                Inches(x),
                Inches(plan.banner_top),
                Inches(_OVERVIEW_WIDTH),
                Inches(_OVERVIEW_BANNER_HEIGHT),
            )
            banner.adjustments[0] = _OVERVIEW_BANNER_RADIUS
            banner.fill.solid()
            banner.fill.fore_color.rgb = RGBColor.from_string(plan.fill)
            banner.line.color.rgb = RGBColor.from_string(plan.border)
            banner.line.width = Pt(1.0)
            banner.shadow.inherit = False
            btf = banner.text_frame
            btf.auto_size = MSO_AUTO_SIZE.NONE
            btf.word_wrap = True
            btf.vertical_anchor = MSO_ANCHOR.MIDDLE
            btf.margin_left = btf.margin_right = Inches(_OVERVIEW_BANNER_PAD_X)
            btf.margin_top = btf.margin_bottom = 0
            bp = btf.paragraphs[0]
            bp.alignment = PP_ALIGN.LEFT
            bp.space_before = bp.space_after = Pt(0)
            bp.line_spacing = 1.0
            _add_run(bp, plan.title, font, 18, True, plan.color)

            box = slide.shapes.add_textbox(
                Inches(x),
                Inches(plan.items_top),
                Inches(_OVERVIEW_WIDTH),
                Inches(plan.items_height),
            )
            frame = box.text_frame
            frame.auto_size = MSO_AUTO_SIZE.NONE
            frame.word_wrap = True
            frame.margin_left = frame.margin_right = frame.margin_top = frame.margin_bottom = 0
            frame.vertical_anchor = MSO_ANCHOR.TOP
            for i, row in enumerate(plan.rows):
                p = frame.add_paragraph() if i else frame.paragraphs[0]
                p.space_before, p.space_after = Pt(row.before), Pt(row.after)
                p.line_spacing = _OVERVIEW_SPACING
                p._p.get_or_add_pPr().set("marL", str(int(Inches(row.indent))))
                _add_run(p, row.text, font, row.size, row.bold, row.color)


def _validate_columns_field(columns: Any, slide_no: int) -> list[dict[str, Any]]:
    if not isinstance(columns, list) or len(columns) != 2:
        raise DeckValidationError(
            f"Slide {slide_no}: two-column comparison requires 'columns' as a list of exactly 2 items",
            slide=slide_no,
            rule="two_column_structure",
        )
    normalized = []
    for col_idx, col in enumerate(columns, 1):
        if not isinstance(col, dict):
            raise DeckValidationError(f"Slide {slide_no}: column {col_idx} must be an object", slide=slide_no, rule="two_column_structure")
        heading = col.get("heading")
        points = col.get("points")
        if not isinstance(heading, str) or not heading.strip() or any(c in heading for c in "\r\n\v\f"):
            raise DeckValidationError(f"Slide {slide_no}: column {col_idx} requires a single-line nonempty heading", slide=slide_no, rule="two_column_structure")
        if (
            not isinstance(points, list)
            or not 1 <= len(points) <= 4
            or any(not isinstance(p, str) or not p.strip() or any(c in p for c in "\r\n\v\f") for p in points)
        ):
            raise DeckValidationError(
                f"Slide {slide_no}: column {col_idx} requires 1-4 nonempty single-line short sentences in 'points'",
                slide=slide_no,
                rule="two_column_structure",
            )
        normalized.append({"heading": heading.strip(), "points": [p.strip() for p in points]})
    return normalized


def enforce_strict_density_slide(
    slide: dict[str, Any],
    slide_no: int,
    *,
    deck_allow_text_only: bool = False,
    enforce_anti_label: bool = False,
) -> None:
    slide_type = slide.get("type")
    if slide_type in {"overview", "next_steps"}:
        return
    archetype = slide.get("archetype")
    fonts = slide.get("font_sizes") or {}
    if not isinstance(fonts, dict):
        raise DeckValidationError(f"Slide {slide_no}: font_sizes must be an object", slide=slide_no, rule="font_sizes")
    min_body = 16.0 if archetype == "two-column" else 18.0
    for role, floor in (("summary", 17.5), ("table", 14.0), ("caption", 14.0), ("body", min_body)):
        if role in fonts:
            val = fonts[role]
            if not isinstance(val, (int, float)) or isinstance(val, bool) or val < floor:
                raise DeckValidationError(
                    f"Slide {slide_no}: font_sizes.{role} ({val}) is below the {floor:g} pt floor",
                    slide=slide_no,
                    rule="font_floor",
                )
    table = next((b for b in slide.get("blocks", []) if b["type"] == "table"), None)
    if table is not None:
        headers, data_rows = table["headers"], table["rows"]
        if len(headers) > 5:
            raise DeckValidationError(
                f"Slide {slide_no}: table has {len(headers)} columns (max 5); move secondary columns to speaker_notes",
                slide=slide_no,
                rule="table_columns",
            )
        max_rows = 4 if archetype == "dual-figure" else 5
        if len(data_rows) > max_rows:
            raise DeckValidationError(
                f"Slide {slide_no}: table has {len(data_rows)} data rows (max {max_rows} for this layout); split or summarize",
                slide=slide_no,
                rule="table_rows",
            )
        for header in headers:
            if display_width(header) > 24:
                raise DeckValidationError(
                    f"Slide {slide_no}: table header '{header}' exceeds display width 24; use a concise standard term without truncating jargon",
                    slide=slide_no,
                    rule="table_header_length",
                )
    if archetype == "two-column":
        cols = slide["columns"]
        for col_idx, col in enumerate(cols, 1):
            bad_head = has_colon_prefix_label(col["heading"])
            if bad_head:
                raise DeckValidationError(
                    f"Slide {slide_no}: column {col_idx} heading must be the scheme name, not a colon label ('{bad_head}：')",
                    slide=slide_no,
                    rule="colon_label",
                )
            for pt_text in col["points"]:
                bad_label = has_colon_prefix_label(pt_text)
                if bad_label:
                    raise DeckValidationError(
                        f"Slide {slide_no}: remove compressed colon prefix label '{bad_label}：' and write a direct plain sentence",
                        slide=slide_no,
                        rule="colon_label",
                    )
        return
    if deck_allow_text_only and archetype is None and not slide.get("strict_density"):
        return
    rows, _ = slide_text_rows(slide)
    max_sentences = 2 if (archetype in {"table", "dual-figure"}) else 3
    if archetype == "dual-figure" and table is not None:
        max_sentences = 0
    if len(rows) > max_sentences:
        raise DeckValidationError(
            f"Slide {slide_no}: detail slide has {len(rows)} short sentences (max {max_sentences}); keep 0-{max_sentences} plain sentences",
            slide=slide_no,
            rule="sentence_count",
        )
    for text, _ in rows:
        if enforce_anti_label:
            bad_label = has_colon_prefix_label(text)
            if bad_label:
                raise DeckValidationError(
                    f"Slide {slide_no}: remove compressed colon prefix label '{bad_label}：' and start directly with subject/condition/verb",
                    slide=slide_no,
                    rule="colon_label",
                )


def validate_deck(deck: dict[str, Any], source_dir: Path, *, daily_report: bool = False,
                  require_archetype: bool = False) -> list[dict[str, Any]]:
    if not isinstance(deck.get("slides"), list) or not deck["slides"]:
        raise DeckValidationError("No report material; provide actual findings and visual assets before rendering", rule="empty_deck")
    strict_deck = bool(daily_report or deck.get("strict_density") or require_archetype)
    enforce_archetype = bool(require_archetype or deck.get("strict_density"))
    allow_text_only = deck.get("allow_text_only") is True
    has_template = bool(deck.get("template_spec"))
    slides = []
    total_visuals = 0
    for index, raw in enumerate(deck["slides"]):
        slide_no = index + 1
        slide = dict(raw)
        if "overview_groups" in slide:
            if has_template:
                raise DeckValidationError("overview_groups requires the built-in layout", slide=slide_no,
                                          rule="template_unsupported_field")
            _validate_overview_groups(slide, slide_no,
                                      strict=daily_report or deck.get("strict_density") or slide.get("strict_density"))
        project_title(slide)
        for sum_key in ("summary", "subtitle"):
            if slide.get(sum_key) is not None and any(c in str(slide[sum_key]) for c in "\r\n\v\f\u2028\u2029"):
                raise DeckValidationError(
                    f"Slide {slide_no}: {sum_key} must stay on a single line without line breaks",
                    slide=slide_no,
                    rule="summary_overflow",
                )
        if slide.get("speaker_notes") is not None and not isinstance(slide["speaker_notes"], str):
            raise DeckValidationError("speaker_notes must be a string", slide=slide_no, rule="speaker_notes")
        if has_template and (slide.get("archetype") is not None or slide.get("columns") is not None):
            raise DeckValidationError(
                f"Slide {slide_no}: archetype and columns require the built-in layout; template_spec uses template_layout slots",
                slide=slide_no,
                rule="template_unsupported_field",
            )
        if "overview_start_index" in slide and "overview_items" not in slide and "overview_groups" not in slide:
            raise DeckValidationError("overview_start_index requires overview_items or overview_groups", slide=slide_no, rule="overview_items")
        if "overview_items" in slide:
            items = slide["overview_items"]
            if slide.get("type") != "overview" or slide.get("blocks") or slide.get("body"):
                raise DeckValidationError("overview_items requires an overview slide without blocks or body", slide=slide_no, rule="overview_items")
            if not isinstance(items, list) or not items:
                raise DeckValidationError("overview_items requires a nonempty list", slide=slide_no, rule="overview_items")
            start_index = slide.get("overview_start_index", 1)
            if isinstance(start_index, bool) or not isinstance(start_index, int) or start_index < 1:
                raise DeckValidationError("overview_start_index must be a positive integer", slide=slide_no, rule="overview_items")
            slide["blocks"] = []
            for number, item in enumerate(items, start_index):
                if not isinstance(item, dict) or not isinstance(item.get("lead"), str) or not item["lead"].strip():
                    raise DeckValidationError("Each overview item requires a nonempty lead", slide=slide_no, rule="overview_items")
                detail = item.get("text", "")
                if not isinstance(detail, str) or any(c in item["lead"] + detail for c in "\r\n\v\f\u2028\u2029"):
                    raise DeckValidationError("Overview items must be single paragraphs; let PowerPoint wrap lines", slide=slide_no, rule="overview_items")
                prefix = f"{number}. {item['lead'].strip()}" + ("：" if detail.strip() else "")
                slide["blocks"].append({"type": "text", "text": prefix + detail.strip(), "bold_prefix": prefix})
        if slide.get("type") == "next_steps":
            if index != len(deck["slides"]) - 1:
                raise DeckValidationError("Next steps must be on the final slide", slide=slide_no, rule="next_steps")
            steps = slide.get("next_steps")
            if not isinstance(steps, list) or not steps or any(not isinstance(step, str) or not step.strip() for step in steps):
                raise DeckValidationError("Next steps require a nonempty list of confirmed actions", slide=slide_no, rule="next_steps")
            if slide.get("blocks") or slide.get("body"):
                raise DeckValidationError("Use next_steps only for the final numbered textbox", slide=slide_no, rule="next_steps")
            slide["blocks"] = [{"type": "text", "text": "\n".join(f"{i}. {step}" for i, step in enumerate(steps, 1))}]
        raw_archetype = slide.get("archetype")
        if (
            raw_archetype is None
            and enforce_archetype
            and not has_template
            and not allow_text_only
            and slide.get("type") not in {"overview", "next_steps"}
        ):
            raise DeckValidationError(
                f"Slide {slide_no}: daily-report detail slides must explicitly declare archetype in {sorted(ARCHETYPES)}",
                slide=slide_no,
                rule="missing_archetype",
            )
        columns = None
        if slide.get("columns") is not None:
            if raw_archetype not in (None, "two-column"):
                raise DeckValidationError(f"Slide {slide_no}: columns is only valid with archetype='two-column'", slide=slide_no, rule="archetype")
            columns = _validate_columns_field(slide["columns"], slide_no)
            slide["columns"] = columns
            slide["archetype"] = "two-column"
        archetype = slide.get("archetype")
        if archetype is not None:
            if slide.get("type") in {"overview", "next_steps"}:
                raise DeckValidationError(f"Slide {slide_no}: archetype is only valid on detail slides", slide=slide_no, rule="archetype")
            if archetype not in ARCHETYPES:
                raise DeckValidationError(
                    f"Slide {slide_no}: unsupported archetype '{archetype}'; choose from {sorted(ARCHETYPES)}",
                    slide=slide_no,
                    rule="archetype",
                )
        blocks = [dict(block) for block in slide.get("blocks", [])]
        if not blocks and slide.get("body"):
            blocks = [{"type": "text", "text": slide["body"]}]
        pictures = tables = 0
        for block in blocks:
            kind = block.get("type") or block.get("kind") or "text"
            if kind not in {"image", "table", "text", "metric", "callout"}:
                raise DeckValidationError(f"Unsupported slide block: {kind}", slide=slide_no, rule="block_type")
            block["type"] = kind
            if kind == "image":
                if not block.get("path"):
                    raise DeckValidationError("An image block is missing its source path", slide=slide_no, rule="image_path")
                path = Path(block["path"]).expanduser()
                path = (source_dir / path).resolve() if not path.is_absolute() else path.resolve()
                if not path.is_file():
                    raise DeckValidationError(f"Missing research image: {path}", slide=slide_no, rule="missing_image")
                try:
                    iw, ih = _image_dimensions(path, verify_svg_render=True)
                except Exception as exc:
                    raise DeckValidationError(f"Slide {slide_no}: {exc}", slide=slide_no, rule="invalid_image") from exc
                block["path"] = str(path)
                block["_image_size"] = [iw, ih]
                pictures += 1
            elif kind == "table":
                if has_template:
                    raise DeckValidationError("Table blocks require the built-in layout", slide=slide_no, rule="template_table")
                validate_table(block)
                tables += 1
        if tables > 1:
            raise DeckValidationError("Use one result table per slide; split additional tables across slides", slide=slide_no, rule="multiple_tables")
        if pictures > 6:
            raise DeckValidationError("Use at most six images in a template layout; place additional figures on another slide", slide=slide_no, rule="too_many_images")
        if slide.get("type") in {"result", "setup", "comparison"} and not (pictures or tables or columns):
            raise DeckValidationError(f"This experimental slide needs its actual image or data table: {slide.get('title', '')}", slide=slide_no, rule="missing_visual")
        slide["blocks"] = blocks
        rows, _ = slide_text_rows(slide)
        if archetype == "figure":
            if pictures != 1 or tables != 0 or columns is not None or len(rows) > 3:
                raise DeckValidationError(
                    f"Slide {slide_no}: archetype='figure' requires 1 image, 0 tables, and 0-3 short sentences",
                    slide=slide_no,
                    rule="archetype_blocks",
                )
        elif archetype == "dual-figure":
            if pictures != 2 or tables > 1 or columns is not None:
                raise DeckValidationError(
                    f"Slide {slide_no}: archetype='dual-figure' requires 2 images and at most 1 table",
                    slide=slide_no,
                    rule="archetype_blocks",
                )
            if tables == 1 and len(rows) > 0:
                raise DeckValidationError(
                    f"Slide {slide_no}: archetype='dual-figure' cannot combine 2 images, a table, and body sentences on one slide",
                    slide=slide_no,
                    rule="archetype_blocks",
                )
            if tables == 0 and len(rows) > 2:
                raise DeckValidationError(
                    f"Slide {slide_no}: archetype='dual-figure' without a table allows at most 2 short sentences",
                    slide=slide_no,
                    rule="archetype_blocks",
                )
        elif archetype == "table":
            if tables != 1 or pictures != 0 or columns is not None or len(rows) > 2:
                raise DeckValidationError(
                    f"Slide {slide_no}: archetype='table' requires 1 table, 0 images, and 0-2 short sentences",
                    slide=slide_no,
                    rule="archetype_blocks",
                )
        elif archetype == "two-column":
            if columns is None or pictures != 0 or tables != 0 or len(blocks) != 0:
                raise DeckValidationError(
                    f"Slide {slide_no}: archetype='two-column' requires 'columns' (2 items) and no image/table/text blocks",
                    slide=slide_no,
                    rule="archetype_blocks",
                )
        if strict_deck or slide.get("strict_density") or archetype is not None:
            enforce_anti_label = bool(
                archetype is not None
                or slide.get("strict_density")
                or (enforce_archetype and not allow_text_only)
            )
            enforce_strict_density_slide(
                slide,
                slide_no,
                deck_allow_text_only=allow_text_only,
                enforce_anti_label=enforce_anti_label,
            )
        slides.append(slide)
        total_visuals += pictures + tables + (1 if columns else 0)
    if total_visuals == 0 and not allow_text_only:
        raise DeckValidationError(
            "No experimental plots, photos or data tables selected; locate assets before making a text-only deck",
            rule="deck_missing_visuals",
        )
    return slides


def image_boxes(count, area, layout):
    if count <= 0:
        return []
    x, y, width, height = area
    gap = 0.15
    if count == 1:
        return [tuple(area)]
    if layout == "wide-strip" and count >= 3:
        top_height = height * 0.62
        bottom_height = height - top_height - gap
        item_width = (width - gap * (count - 2)) / (count - 1)
        return [(x, y, width, top_height)] + [
            (x + index * (item_width + gap), y + top_height + gap, item_width, bottom_height)
            for index in range(count - 1)]
    if layout == "stacked-left" and count == 3:
        half_width = (width - gap) / 2
        half_height = (height - gap) / 2
        return [(x, y, half_width, half_height), (x, y + half_height + gap, half_width, half_height),
                (x + half_width + gap, y, half_width, height)]
    columns = 2 if count <= 4 else 3
    rows = math.ceil(count / columns)
    item_width = (width - gap * (columns - 1)) / columns
    item_height = (height - gap * (rows - 1)) / rows
    return [(x + (index % columns) * (item_width + gap), y + (index // columns) * (item_height + gap),
             item_width, item_height) for index in range(count)]


def _plan_caption(block: dict[str, Any], box_w: float, box_h: float, requested_size: float,
                  *, strict: bool, default_position: str, default_height: float, slide_no: int) -> tuple[str, float, float, str] | None:
    raw_caption = str(block.get("caption") or "")
    segments = _caption_segments(raw_caption)
    if not segments:
        return None
    caption = "\n".join(segments)
    position = str(block.get("caption_position") or default_position)
    if position not in {"top", "bottom"}:
        raise DeckValidationError(f"Slide {slide_no}: caption_position must be 'top' or 'bottom'", slide=slide_no, rule="caption_position")
    if not strict and position == "bottom" and len(segments) == 1:
        return caption, requested_size, default_height, position
    min_cap = 14.0 if strict else 12.0
    candidates = sorted({float(requested_size), *(s for s in (18.0, 16.0, 15.0, 14.0, 13.0, 12.0) if min_cap <= s <= requested_size)}, reverse=True)
    for size in candidates:
        if size < min_cap:
            continue
        lines = _caption_line_count(raw_caption, box_w, size, capacity_factor=0.9)
        if lines <= 2:
            min_box_h = 0.34 if lines == 1 else 0.56
            needed_h = (lines * size * 1.28) / 72.0 + (0.02 if position == "top" else 0.06)
            cap_h = max(min_box_h, round(needed_h, 4))
            if box_h - cap_h - 0.04 >= 1.10:
                return caption, size, cap_h, position
    raise DeckValidationError(
        f"Slide {slide_no}: image caption exceeds 2 lines at >= {min_cap:g} pt in {box_w:.2f} in width; shorten caption",
        slide=slide_no,
        rule="caption_overflow",
    )


def plan_slide_geometry(
    deck: dict[str, Any],
    content: dict[str, Any],
    base_layout: dict[str, Any],
    *,
    slide_no: int = 1,
    strict_density: bool = False,
) -> dict[str, Any]:
    layout = copy.deepcopy(base_layout)
    for key, override in content.get("layout_overrides", {}).items():
        if key not in layout or not isinstance(layout[key], dict) or not isinstance(override, dict):
            raise DeckValidationError(f"Invalid layout override: {key}", slide=slide_no, rule="layout_override")
        layout[key].update(override)
    fonts = content.get("font_sizes", {})
    archetype = content.get("archetype")
    slide_strict = bool(strict_density or content.get("strict_density") or archetype is not None)
    cap_factor = 0.9 if slide_strict else 1.0

    # 1. Title planning & width closure
    title = str(content.get("title") or f"Slide {slide_no}")
    chapter = str(content.get("section") or content.get("kicker") or title)
    title_spec = layout["title"]
    title_box = title_spec["box"]
    if "overview_groups" in content:
        if not single_line_fits(chapter, title_box[2], title_box[3], 36, capacity_factor=0.9):
            raise DeckValidationError("Overview title must fit one line at 36 pt", slide=slide_no, rule="title_overflow")
        return {"layout": layout, "title": ("single", chapter, 36), "subtitle": None,
                "overview": _plan_overview(content, slide_no), "columns": None,
                "body": None, "table": None, "images": []}
    title_parts = project_title(content)
    if title_parts:
        proj, topic = title_parts
        explicit_title = "title" in fonts
        requested_title = float(fonts.get("title", title_spec["font_size"]))
        if slide_strict:
            if explicit_title:
                if requested_title < 24 or not project_title_fits(proj, topic, requested_title, title_box[2], capacity_factor=0.9):
                    raise DeckValidationError(
                        f"Slide {slide_no}: project/topic title overflows single-line width at {requested_title:g} pt",
                        slide=slide_no,
                        rule="title_overflow",
                    )
                final_title_size = requested_title
            else:
                title_candidates = [s for s in sorted({requested_title, *(v for v in FONT_STEPS if 24 <= v <= requested_title)}, reverse=True) if s >= 24]
                fitted = next((s for s in title_candidates if project_title_fits(proj, topic, s, title_box[2], capacity_factor=0.9)), None)
                if fitted is None:
                    raise DeckValidationError(
                        f"Slide {slide_no}: project/topic title overflows single-line width even at 24 pt; shorten title",
                        slide=slide_no,
                        rule="title_overflow",
                    )
                final_title_size = fitted
        else:
            final_title_size = requested_title
        planned_title = ("project", proj, topic, final_title_size)
    else:
        requested_title = float(fonts.get("title", title_spec["font_size"]))
        min_title = 24.0 if slide_strict else 18.0
        try:
            final_title_size = text_size([(chapter, True)], title_box[2], title_box[3], requested_title,
                                         capacity_factor=cap_factor, minimum=min_title)
        except ValueError as exc:
            raise DeckValidationError(f"Slide {slide_no}: title does not fit at >= {min_title:g} pt", slide=slide_no, rule="title_overflow") from exc
        planned_title = ("single", chapter, final_title_size)

    # 2. Summary strip single-line closure
    subtitle = str(content.get("summary") or content.get("subtitle") or (title if title != chapter and not title_parts else ""))
    planned_subtitle = None
    if subtitle:
        sub_spec = layout["subtitle"]
        sub_box = sub_spec["box"]
        requested_sub = float(fonts.get("summary", sub_spec["font_size"]))
        if slide_strict:
            usable_sub_w = max(1.0, sub_box[2] - 0.32)
            sub_candidates = [s for s in sorted({requested_sub, 20.0, 19.0, 18.0, 17.5}, reverse=True) if 17.5 <= s <= requested_sub]
            fitted_sub = next((s for s in sub_candidates if single_line_fits(subtitle, usable_sub_w, sub_box[3], s, capacity_factor=0.9)), None)
            if fitted_sub is None:
                raise DeckValidationError(
                    f"Slide {slide_no}: summary strip exceeds single-line capacity at >= 17.5 pt; tighten the summary sentence",
                    slide=slide_no,
                    rule="summary_overflow",
                )
            planned_subtitle = (subtitle, fitted_sub)
        else:
            final_sub = text_size([(subtitle, True)], sub_box[2], sub_box[3], requested_sub)
            planned_subtitle = (subtitle, final_sub)

    pictures = [block for block in content["blocks"] if block["type"] == "image"]
    table = next((block for block in content["blocks"] if block["type"] == "table"), None)
    rows, prefixes = slide_text_rows(content)

    # 3. Archetype layouts
    if archetype == "two-column":
        cols = content["columns"]
        col_w = 6.12
        left_x, right_x = 0.30, 6.91
        head_y, head_h = 1.62, 0.44
        pts_y, pts_h = 2.20, 4.92
        req_col_size = float(fonts.get("body", 18))
        for col_idx, col in enumerate(cols, 1):
            if not single_line_fits(col["heading"], col_w, head_h, 18.0, capacity_factor=0.9):
                raise DeckValidationError(
                    f"Slide {slide_no}: column {col_idx} heading overflows single line at 18 pt",
                    slide=slide_no,
                    rule="two_column_heading",
                )
        try:
            left_sz = text_size([(p, False) for p in cols[0]["points"]], col_w, pts_h, req_col_size, 10, capacity_factor=0.9, minimum=16)
            right_sz = text_size([(p, False) for p in cols[1]["points"]], col_w, pts_h, req_col_size, 10, capacity_factor=0.9, minimum=16)
        except ValueError as exc:
            raise DeckValidationError(f"Slide {slide_no}: two-column points do not fit at >= 16 pt", slide=slide_no, rule="two_column_overflow") from exc
        common_sz = min(left_sz, right_sz)
        return {
            "layout": layout,
            "title": planned_title,
            "subtitle": planned_subtitle,
            "body": None,
            "columns": {
                "head_size": 18.0,
                "body_size": common_sz,
                "divider_box": (6.665, 1.66, 0.015, 5.36),
                "items": [
                    (cols[0]["heading"], [(p, False) for p in cols[0]["points"]], (left_x, head_y, col_w, head_h), (left_x, 2.08, col_w, 0.02), (left_x, pts_y, col_w, pts_h)),
                    (cols[1]["heading"], [(p, False) for p in cols[1]["points"]], (right_x, head_y, col_w, head_h), (right_x, 2.08, col_w, 0.02), (right_x, pts_y, col_w, pts_h)),
                ],
            },
            "table": None,
            "images": [],
        }

    if archetype in {"figure", "dual-figure", "table"}:
        cx, cy, cw, ch = 0.24, 1.54, 12.85, 5.68
        planned_body = None
        planned_table = None
        planned_images = []
        default_cap_pos = str(content.get("caption_position") or "top")
        req_cap_size = float(fonts.get("caption", 15))

        if archetype == "figure":
            img_block = pictures[0]
            iw, ih = img_block.get("_image_size") or _image_dimensions(Path(img_block["path"]))
            aspect = iw / max(1, ih)
            if not rows:
                img_box = (cx, cy, cw, ch)
            elif aspect >= 1.75:
                req_body_sz = float(fonts.get("body", 19))
                cap_units = max(1.0, cw * 72.0 / req_body_sz * 1.65 * 0.9)
                est_lines = sum(max(1, math.ceil(display_width(t) / cap_units)) for t, _ in rows)
                needed_h = (est_lines * req_body_sz * 1.3 + max(0, len(rows) - 1) * 10) / 72.0 + 0.12
                body_h = min(1.50, max(0.82, needed_h))
                gap = 0.16
                img_box = (cx, cy, cw, ch - body_h - gap)
                body_box = (cx, cy + ch - body_h, cw, body_h)
                try:
                    body_sz = text_size(rows, body_box[2], body_box[3], req_body_sz, 10, capacity_factor=0.9, minimum=18)
                except ValueError as exc:
                    raise DeckValidationError(f"Slide {slide_no}: figure short sentences do not fit at >= 18 pt", slide=slide_no, rule="body_overflow") from exc
                planned_body = (rows, body_box, body_sz, 10, None)
            else:
                img_w = round(cw * 0.62, 3)
                gap = 0.24
                body_w = cw - img_w - gap
                img_box = (cx, cy, img_w, ch)
                body_box = (cx + img_w + gap, cy + 0.10, body_w, ch - 0.20)
                req_body_sz = float(fonts.get("body", 20))
                try:
                    body_sz = text_size(rows, body_box[2], body_box[3], req_body_sz, 10, capacity_factor=0.9, minimum=18)
                except ValueError as exc:
                    raise DeckValidationError(f"Slide {slide_no}: figure side sentences do not fit at >= 18 pt", slide=slide_no, rule="body_overflow") from exc
                planned_body = (rows, body_box, body_sz, 10, None)
            cap_spec = _plan_caption(img_block, img_box[2], img_box[3], req_cap_size, strict=True, default_position=default_cap_pos, default_height=0.36, slide_no=slide_no)
            planned_images.append((img_block, img_box, cap_spec))

        elif archetype == "dual-figure":
            gap_x = 0.25
            col_w = (cw - gap_x) / 2.0
            if table is not None:
                req_tbl_sz = float(fonts.get("table", 15))
                try:
                    tbl_plan = plan_table(table, (cx, cy, cw, 2.70), req_tbl_sz, strict_density=True)
                except TableOrphanWrapError as exc:
                    raise DeckValidationError(f"Slide {slide_no}: {exc}", slide=slide_no, rule="table_orphan_wrap") from exc
                except ValueError as exc:
                    raise DeckValidationError(f"Slide {slide_no}: {exc}", slide=slide_no, rule="table_overflow") from exc
                tbl_h = sum(tbl_plan[2])
                gap_y = 0.18
                img_h = ch - tbl_h - gap_y
                if img_h < 2.45:
                    raise DeckValidationError(f"Slide {slide_no}: dual-figure table leaves insufficient height for images", slide=slide_no, rule="table_overflow")
                table_box = (cx, cy + img_h + gap_y, cw, tbl_h)
                planned_table = (table, table_box, tbl_plan)
            elif rows:
                req_body_sz = float(fonts.get("body", 19))
                cap_units = max(1.0, cw * 72.0 / req_body_sz * 1.65 * 0.9)
                est_lines = sum(max(1, math.ceil(display_width(t) / cap_units)) for t, _ in rows)
                body_h = min(1.30, max(0.75, (est_lines * req_body_sz * 1.3 + max(0, len(rows) - 1) * 10) / 72.0 + 0.12))
                gap_y = 0.18
                img_h = ch - body_h - gap_y
                body_box = (cx, cy + img_h + gap_y, cw, body_h)
                try:
                    body_sz = text_size(rows, body_box[2], body_box[3], req_body_sz, 10, capacity_factor=0.9, minimum=18)
                except ValueError as exc:
                    raise DeckValidationError(f"Slide {slide_no}: dual-figure short sentences do not fit at >= 18 pt", slide=slide_no, rule="body_overflow") from exc
                planned_body = (rows, body_box, body_sz, 10, None)
            else:
                img_h = ch
            raw_boxes = [(cx, cy, col_w, img_h), (cx + col_w + gap_x, cy, col_w, img_h)]
            cap_specs = [
                _plan_caption(pic, box[2], box[3], req_cap_size, strict=True, default_position=default_cap_pos, default_height=0.36, slide_no=slide_no)
                for pic, box in zip(pictures, raw_boxes)
            ]
            if all(spec is not None and spec[3] == "top" for spec in cap_specs):
                shared_h = max(spec[2] for spec in cap_specs if spec is not None)
                shared_sz = min(spec[1] for spec in cap_specs if spec is not None)
                cap_specs = [(spec[0], shared_sz, shared_h, spec[3]) for spec in cap_specs if spec is not None]
            planned_images = list(zip(pictures, raw_boxes, cap_specs))

        elif archetype == "table":
            req_tbl_sz = float(fonts.get("table", 16 if not rows else 15))
            if rows:
                req_body_sz = float(fonts.get("body", 19))
                cap_units = max(1.0, cw * 72.0 / req_body_sz * 1.65 * 0.9)
                est_lines = sum(max(1, math.ceil(display_width(t) / cap_units)) for t, _ in rows)
                body_h = min(1.35, max(0.65, (est_lines * req_body_sz * 1.3 + max(0, len(rows) - 1) * 10) / 72.0 + 0.12))
                body_box = (cx, cy + 0.02, cw, body_h)
                try:
                    body_sz = text_size(rows, body_box[2], body_box[3], req_body_sz, 10, capacity_factor=0.9, minimum=18)
                except ValueError as exc:
                    raise DeckValidationError(f"Slide {slide_no}: table lead-in sentences do not fit at >= 18 pt", slide=slide_no, rule="body_overflow") from exc
                planned_body = (rows, body_box, body_sz, 10, None)
                gap_y = 0.18
                table_box = (cx, cy + 0.02 + body_h + gap_y, cw, ch - 0.02 - body_h - gap_y)
            else:
                table_box = (cx, cy + 0.04, cw, ch - 0.08)
            try:
                tbl_plan = plan_table(table, table_box, req_tbl_sz, strict_density=True)
            except TableOrphanWrapError as exc:
                raise DeckValidationError(f"Slide {slide_no}: {exc}", slide=slide_no, rule="table_orphan_wrap") from exc
            except ValueError as exc:
                raise DeckValidationError(f"Slide {slide_no}: {exc}", slide=slide_no, rule="table_overflow") from exc
            planned_table = (table, table_box, tbl_plan)

        return {
            "layout": layout,
            "title": planned_title,
            "subtitle": planned_subtitle,
            "body": planned_body,
            "columns": None,
            "table": planned_table,
            "images": planned_images,
        }

    # 4. Legacy / overview / next_steps / weekly group-meeting layouts
    image_area = list(layout["content"]["box"])
    planned_body = None
    if rows:
        body_area = list(image_area)
        if table:
            body_area[3] = min(1.05, image_area[3] / 4)
            image_area[1] += body_area[3] + 0.15
            image_area[3] -= body_area[3] + 0.15
        elif pictures:
            fraction = float(content.get("body_fraction", 0.27))
            if not 0.1 <= fraction <= 0.6:
                raise DeckValidationError("body_fraction must be between 0.1 and 0.6", slide=slide_no, rule="body_fraction")
            body_area[2] = image_area[2] * fraction
            image_area[0] += body_area[2] + 0.2
            image_area[2] -= body_area[2] + 0.2
        size = fonts.get("body", layout.get("body", {}).get("font_size", 22))
        overview = content.get("type") == "overview"
        spacing = 18 if overview else 8
        if overview and text_size(rows, body_area[2], body_area[3], size, spacing) != size:
            raise DeckValidationError("Overview text does not fit; shorten explanations or enlarge the body area", slide=slide_no, rule="overview_overflow")
        try:
            fitted_body = text_size(rows, body_area[2], body_area[3], size, spacing,
                                    capacity_factor=cap_factor if not overview else 1.0, minimum=18)
        except ValueError as exc:
            raise DeckValidationError(str(exc), slide=slide_no, rule="body_overflow") from exc
        planned_body = (rows, tuple(body_area), fitted_body, spacing, prefixes if overview else None)

    planned_table = None
    if table:
        table_area = list(image_area)
        if pictures:
            image_area[2] *= 0.55
            table_area[0] += image_area[2] + 0.2
            table_area[2] -= image_area[2] + 0.2
        try:
            tbl_plan = plan_table(table, table_area, fonts.get("table", 16), strict_density=slide_strict)
        except TableOrphanWrapError as exc:
            raise DeckValidationError(str(exc), slide=slide_no, rule="table_orphan_wrap") from exc
        except ValueError as exc:
            raise DeckValidationError(str(exc), slide=slide_no, rule="table_overflow") from exc
        planned_table = (table, tuple(table_area), tbl_plan)

    boxes = image_boxes(len(pictures), image_area, content.get("layout"))
    req_cap_size = fonts.get("caption", layout["caption"]["font_size"])
    default_cap_h = layout["caption"]["height"]
    planned_images = [
        (
            block,
            box,
            _plan_caption(block, box[2], box[3], req_cap_size, strict=slide_strict,
                          default_position=str(content.get("caption_position") or "bottom"),
                          default_height=default_cap_h, slide_no=slide_no),
        )
        for block, box in zip(pictures, boxes)
    ]
    return {
        "layout": layout,
        "title": planned_title,
        "subtitle": planned_subtitle,
        "body": planned_body,
        "columns": None,
        "table": planned_table,
        "images": planned_images,
    }


def _checked_geometry(deck, content, base_layout, *, slide_no, strict_density):
    plan = plan_slide_geometry(deck, content, base_layout, slide_no=slide_no, strict_density=strict_density)
    if not (strict_density or content.get("strict_density")) or content.get("type") in {"overview", "next_steps"}:
        return plan
    archetype = content.get("archetype")
    if archetype == "two-column":
        widths = [display_width(point) for col in content["columns"] for point in col["points"]]
    else:
        widths = [display_width(text) for text, _ in slide_text_rows(content)[0]]
    limit = {"figure": 200, "dual-figure": 150, "table": 100}.get(archetype)
    if any(w > 110 for w in widths) or (limit is not None and sum(widths) > limit):
        reason = f"单条宽度 {max(widths)} 超过 110" if max(widths) > 110 else f"全页补充句宽度 {sum(widths)} 超过 {limit}"
        raise DeckValidationError(f"Slide {slide_no}: {reason}，请删重复分句或移入 speaker_notes，禁止缩写标准专业术语",
                                  slide=slide_no, rule="body_length")
    return plan


def make_pptx(deck, slides, output_path, *, template_test=False, strict_density=False):
    if output_path.exists():
        raise FileExistsError(output_path)
    effective_strict = bool(strict_density or deck.get("strict_density"))
    if deck.get("template_spec"):
        if deck.get("profile_path"):
            raise ValueError("Choose template_spec or profile_path, not both")
        from template_deck import make_template_pptx
        return make_template_pptx(deck, slides, output_path, Path(deck["template_spec"]),
                                  template_test=template_test, strict_density=effective_strict)
    if template_test:
        raise ValueError("--template-test requires template_spec")
    profile_path = Path(deck.get("profile_path") or PROFILE_PATH).resolve()
    profile = json.loads(profile_path.read_text(encoding="utf-8-sig"))
    base_layout = profile["layout"]
    font = profile["font_family"][0]
    presentation = Presentation()
    presentation.slide_width, presentation.slide_height = base_layout["slide_size_emu"]
    assets = []
    for index, content in enumerate(slides, 1):
        plan = _checked_geometry(deck, content, base_layout, slide_no=index, strict_density=effective_strict)
        layout = plan["layout"]
        slide = presentation.slides.add_slide(presentation.slide_layouts[6])
        slide.background.fill.solid()
        slide.background.fill.fore_color.rgb = RGBColor(255, 255, 255)
        line = slide.shapes.add_shape(MSO_SHAPE.RECTANGLE, *[Inches(v) for v in layout["divider"]["box"]])
        line.fill.solid()
        line.fill.fore_color.rgb = RGBColor.from_string(layout["divider"]["color"])
        line.line.fill.background()
        spec = layout["title"]
        if plan["title"][0] == "project":
            _, proj, topic, t_size = plan["title"]
            add_project_title(slide, proj, topic, spec, t_size, font)
        else:
            _, chapter, t_size = plan["title"]
            add_text(slide, [(chapter, True)], *spec["box"], t_size, spec["color"], fit=False, font=font)
        if plan["subtitle"] is not None:
            subtitle, sub_size = plan["subtitle"]
            sub_spec = layout["subtitle"]
            strip = slide.shapes.add_shape(MSO_SHAPE.RECTANGLE, *[Inches(v) for v in sub_spec["box"]])
            strip.fill.solid()
            strip.fill.fore_color.rgb = RGBColor.from_string(sub_spec["fill"])
            strip.line.fill.background()
            add_text(slide, [(subtitle, True)], *sub_spec["box"], sub_size, sub_spec["color"], fit=False, font=font, centered=True)
        if "overview" in plan:
            _add_overview(slide, plan["overview"], font)
        if plan["body"] is not None:
            b_rows, b_box, b_size, b_spacing, b_prefixes = plan["body"]
            add_text(slide, b_rows, *b_box, b_size, font=font, fit=False,
                     paragraph_spacing=b_spacing, bold_prefixes=b_prefixes)
        if plan["columns"] is not None:
            col_plan = plan["columns"]
            div_box = col_plan["divider_box"]
            v_line = slide.shapes.add_shape(MSO_SHAPE.RECTANGLE, *[Inches(v) for v in div_box])
            v_line.fill.solid()
            v_line.fill.fore_color.rgb = RGBColor.from_string(BORDER_LIGHT)
            v_line.line.fill.background()
            for heading, pts, head_box, u_box, pts_box in col_plan["items"]:
                add_text(slide, [(heading, True)], *head_box, col_plan["head_size"], PRIMARY_BLUE, fit=False, font=font)
                u_line = slide.shapes.add_shape(MSO_SHAPE.RECTANGLE, *[Inches(v) for v in u_box])
                u_line.fill.solid()
                u_line.fill.fore_color.rgb = RGBColor.from_string(BORDER_HEADER)
                u_line.line.fill.background()
                add_text(slide, pts, *pts_box, col_plan["body_size"], INK, fit=False, font=font, paragraph_spacing=10)
        if plan["table"] is not None:
            tbl_block, tbl_box, tbl_plan = plan["table"]
            add_table(slide, tbl_block, tbl_box, font, planned=tbl_plan, strict_density=effective_strict)
        slide.notes_slide.notes_text_frame.text = "\n".join(filter(None, [
            str(deck.get("footer") or deck.get("date") or ""),
            str(content.get("status") or ""),
            str(content.get("speaker_notes") or "").strip(),
        ]))
        for block, box, cap_spec in plan["images"]:
            path = Path(block["path"])
            source_hash = hashlib.sha256(path.read_bytes()).hexdigest()
            raster = raster_bytes(path)
            if hashlib.sha256(path.read_bytes()).hexdigest() != source_hash:
                raise ValueError(f"Research image changed while rendering: {path}")
            if cap_spec is not None:
                _, cap_sz, cap_h, cap_pos = cap_spec
                add_image(slide, block, raster, *box, caption_size=cap_sz, caption_space=cap_h,
                          font=font, caption_position=cap_pos)
            else:
                add_image(slide, block, raster, *box, font=font)
            assets.append({"slide": index, "path": str(path), "sha256": source_hash,
                           "embedded_sha256": hashlib.sha256(raster).hexdigest(),
                           "caption": block.get("caption", ""), "role": block.get("role", "unverified"),
                           "source": block.get("source", ""), "period": block.get("period", "unknown")})
    presentation.save(output_path)
    return assets

class RenderFailure(RuntimeError):
    def __init__(self, message, manifest):
        super().__init__(message)
        self.manifest = manifest


class ExportFailure(RuntimeError):
    def __init__(self, message, stage, details=None):
        super().__init__(message)
        self.stage = stage
        self.details = details or {}


class ManifestWriteFailure(RuntimeError):
    stage = "manifest"


def file_hash(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def inspect_pptx(path, expected_count=None):
    import zipfile
    with zipfile.ZipFile(path) as archive:
        bad = archive.testzip()
        if bad:
            raise ValueError(f"Corrupt PPTX part: {bad}")
    presentation = Presentation(path)
    count = len(presentation.slides)
    if count < 1 or (expected_count is not None and count != expected_count):
        raise ValueError("PPTX slide count does not match the requested deck")
    return count


def export_pptx(pptx_path, pdf_path, slide_paths, *, config=None, stage_callback=None):
    config = config if config is not None else load_config(discovery_dir=pptx_path.parent)
    values = config["values"]
    default_runner = Path(__file__).resolve().parents[2] / "libreoffice-runner/scripts/libreoffice_run.py"
    runner = Path(values.get("lo_runner") or default_runner).resolve()
    stage = "libreoffice"
    details = {}
    def signal(state):
        if stage_callback:
            stage_callback(stage, state, details)
    try:
        signal("pending")
        if not runner.is_file():
            raise RuntimeError("Install libreoffice-runner alongside lab-report-slides, or set LAB_REPORT_LO_RUNNER")
        work = Path(values["work_root"]) if values.get("work_root") else None
        diagnostics = Path(values.get("diagnostics_root") or pdf_path.parent / "diagnostics")
        if work is not None:
            work.mkdir(parents=True, exist_ok=True)
        command = [sys.executable, "-X", "utf8", str(runner), "pdf", str(pptx_path), str(pdf_path),
                   "--queue-timeout", "60", "--run-timeout", "120",
                   "--diagnostics-root", str(diagnostics)]
        if work is not None:
            command.extend(["--work-root", str(work)])
        if values.get("soffice"):
            command.extend(["--soffice", values["soffice"]])
        result = subprocess.run(command, capture_output=True, text=True, encoding="utf-8")
        details = {"command": command, "returncode": result.returncode,
                   "stdout": result.stdout, "stderr": getattr(result, "stderr", "")}
        try:
            report = json.loads(result.stdout)
            if not isinstance(report, dict):
                raise ValueError("Expected a JSON object")
        except (json.JSONDecodeError, ValueError) as exc:
            raise RuntimeError("LibreOffice runner did not return JSON; run check_dependencies.py with the same Python interpreter") from exc
        details["runner"] = report
        if result.returncode or report.get("ok") is not True:
            raise RuntimeError(f"PPTX rendering failed: {report.get('error')}: {report.get('message')}")
        if not pdf_path.is_file():
            raise RuntimeError("Runner reported success but PDF is missing")
        signal("passed")
        stage, details = "png", {}
        signal("pending")
        presentation = Presentation(pptx_path)
        page_height = round(SLIDE_WIDTH * presentation.slide_height / presentation.slide_width)
        poppler = values.get("pdftoppm") or shutil.which("pdftoppm")
        if not poppler:
            raise RuntimeError("pdftoppm is required for page inspection")
        with tempfile.TemporaryDirectory(prefix="lab-pages-", dir=work) as temporary:
            prefix = Path(temporary) / "page"
            command = [poppler, "-png", "-scale-to-x", str(SLIDE_WIDTH), "-scale-to-y", str(page_height),
                       "-aa", "yes", "-aaVector", "yes", str(pdf_path), str(prefix)]
            result = subprocess.run(command, capture_output=True, text=True, encoding="utf-8", timeout=120)
            details = {"command": command, "returncode": result.returncode,
                       "stdout": getattr(result, "stdout", ""), "stderr": getattr(result, "stderr", "")}
            if result.returncode:
                raise RuntimeError(f"PDF page export failed: {details['stderr']}")
            pages = sorted(Path(temporary).glob("page-*.png"), key=lambda p: int(p.stem.rsplit("-", 1)[1]))
            if len(pages) != len(slide_paths):
                raise RuntimeError("PPTX and rendered page counts differ")
            for source, target in zip(pages, slide_paths):
                with Image.open(source) as page:
                    if page.size != (SLIDE_WIDTH, page_height):
                        raise RuntimeError("Unexpected rendered page dimensions")
                with target.open("xb") as destination:
                    destination.write(source.read_bytes())
        signal("passed")
    except Exception as exc:
        if isinstance(exc, (ExportFailure, ManifestWriteFailure)):
            raise
        raise ExportFailure(str(exc), stage, details) from exc


def _template_record(deck):
    if deck.get("template_spec"):
        spec_path = Path(deck["template_spec"])
        spec = json.loads(spec_path.read_text(encoding="utf-8-sig"))
        source = Path(spec["template_path"]).expanduser()
        if not source.is_absolute():
            source = (spec_path.parent / source).resolve()
        return {"mode": "native_template", "spec_path": str(spec_path),
                "spec_sha256": file_hash(spec_path), "source": str(source), "sha256": file_hash(source)}
    profile = Path(deck.get("profile_path") or PROFILE_PATH).resolve()
    return {"mode": "style_profile", "path": str(profile), "sha256": file_hash(profile),
            "source": json.loads(profile.read_text(encoding="utf-8-sig"))["source"]}


def _check_template(record):
    if record["mode"] == "native_template":
        pairs = [(record["spec_path"], record["spec_sha256"]), (record["source"], record["sha256"])]
    else:
        pairs = [(record["path"], record["sha256"])]
    if any(file_hash(path) != expected for path, expected in pairs):
        raise ValueError("Template or template spec changed during report rendering; review the inputs and regenerate")


def _write_manifest(path, manifest, *, primary_error=None):
    try:
        atomic_write_json(path, manifest)
        return True
    except Exception as exc:
        # Never turn an earlier conversion failure into only a diagnostic-write error.
        message = f"Manifest write failed: {exc}. Previous manifest, if any, was not deliberately removed; recovery is not confirmed."
        if primary_error is None:
            raise ManifestWriteFailure(message) from exc
        manifest["manifest_write_error"] = message
        emit_json({"error": str(primary_error), "manifest_write_error": message}, stream=sys.stderr)
        return False


def _save_diagnostic(manifest, name, payload):
    target = Path(manifest["files"]["manifest"]).parent / f"{manifest['stem']}.{name}.json"
    try:
        atomic_write_json(target, payload)
        manifest.setdefault("diagnostics", {})[name] = str(target)
    except Exception as exc:
        manifest.setdefault("diagnostic_write_errors", []).append(str(exc))
        manifest.setdefault("diagnostic_details", {})[name] = payload


def _run_outputs(manifest, config, generate=None, template_check=None, expected_pptx_sha256=None):
    path = Path(manifest["files"]["manifest"])
    pptx = Path(manifest["files"]["pptx"])
    stage = "pptx"
    work = Path(config["values"]["work_root"]) if config["values"].get("work_root") else None
    token = WORK_ROOT.set(work)
    def signal(name, status, details):
        nonlocal stage
        stage = name
        manifest["stages"][name] = status
        if details:
            _save_diagnostic(manifest, name, details)
        if status == "passed":
            paths = ([manifest["files"]["pdf"]] if name == "libreoffice" and "pdf" in manifest["files"]
                     else manifest["files"].get("png", []) if name == "png" else [])
            for item in paths:
                manifest["file_hashes"][item] = file_hash(item)
        _write_manifest(path, manifest)
    try:
        _write_manifest(path, manifest)
        if work is not None:
            work.mkdir(parents=True, exist_ok=True)
        if generate:
            manifest["assets"] = generate()
        actual_hash = file_hash(pptx)
        if expected_pptx_sha256 is not None and actual_hash != expected_pptx_sha256:
            raise ValueError("PPTX changed after resume validation; regenerate before rendering")
        manifest["pptx_sha256"] = actual_hash
        manifest["file_hashes"][str(pptx)] = manifest["pptx_sha256"]
        manifest["stages"]["pptx"] = "passed"
        _write_manifest(path, manifest)
        stage = "structure"
        inspect_pptx(pptx, manifest["slide_count"])
        manifest["stages"]["structure"] = "passed"
        _write_manifest(path, manifest)
        if manifest["pdf_render"] or manifest["html_preview"]:
            work = Path(config["values"]["work_root"]) if config["values"].get("work_root") else None
            temporary_pdf = None
            if "pdf" in manifest["files"]:
                pdf_path = Path(manifest["files"]["pdf"])
            else:
                temporary_pdf = tempfile.TemporaryDirectory(prefix="lab-report-pdf-", dir=work)
                pdf_path = Path(temporary_pdf.name) / "render.pdf"
            try:
                export_pptx(pptx, pdf_path, [Path(p) for p in manifest["files"]["png"]],
                            config=config, stage_callback=signal)
            finally:
                if temporary_pdf is not None:
                    temporary_pdf.cleanup()
        if manifest["html_preview"]:
            stage = "html"
            images = "".join(f'<img alt="{html.escape(title, quote=True)}" src="data:image/png;base64,{base64.b64encode(Path(p).read_bytes()).decode()}" />'
                             for title, p in zip(manifest["slide_titles"], manifest["files"]["png"]))
            html_path = path.parent / f"{manifest['stem']}.html"
            with html_path.open("x", encoding="utf-8") as output:
                output.write('<!doctype html><meta charset="utf-8"><title>Lab report</title><style>body{margin:0;background:#ddd}img{display:block;width:min(100%,1600px);height:auto;margin:0 auto 16px}</style>' + images)
            manifest["file_hashes"][str(html_path)] = file_hash(html_path)
            manifest["files"]["html"] = str(html_path)
            manifest["stages"]["html"] = "passed"
        stage = "structure"
        if file_hash(pptx) != manifest["pptx_sha256"]:
            raise ValueError("PPTX changed during rendering; regenerate and inspect the new file")
        if template_check:
            template_check()
        manifest["ok"] = True
        manifest["status"] = "rendered_visual_pending" if "png" in manifest["files"] else "native_pending"
        _write_manifest(path, manifest)
        return manifest
    except Exception as exc:
        stage = getattr(exc, "stage", stage)
        manifest["ok"] = False
        manifest["status"] = "failed"
        manifest["failed_stage"] = stage
        manifest["error"] = str(exc)
        if stage in manifest["stages"]:
            manifest["stages"][stage] = "failed"
        if isinstance(exc, ExportFailure):
            _save_diagnostic(manifest, stage, exc.details)
        _save_diagnostic(manifest, "failure", {"stage": stage, "error": str(exc),
                                             "pptx": str(pptx), "pptx_exists": pptx.is_file()})
        _write_manifest(path, manifest, primary_error=exc)
        raise RenderFailure(str(exc), manifest) from exc
    finally:
        WORK_ROOT.reset(token)


def _new_manifest(output_dir, stem, requested_stem, count, titles, config, *, pdf_render=False, html_preview=False):
    manifest = {"schema_version": 3, "ok": False, "status": "running", "requested_stem": requested_stem,
            "stem": stem, "slide_count": count, "slide_titles": titles, "render_source": "pptx",
            "pdf_render": pdf_render, "html_preview": html_preview,
            "editable_text": True, "independent_images": True, "assets": [], "file_hashes": {},
            "config": config, "stages": {name: "not_run" for name in
                       ("pptx", "structure", "visual", "powerpoint")},
            "files": {"pptx": str(output_dir / f"{stem}.pptx"),
                      "manifest": str(output_dir / f"{stem}.manifest.json")}}
    if pdf_render or html_preview:
        manifest["stages"].update({"libreoffice": "not_run", "png": "not_run"})
        manifest["files"]["png"] = [str(output_dir / f"{stem}_{i:02d}.png") for i in range(1, count + 1)]
    if pdf_render:
        manifest["files"]["pdf"] = str(output_dir / f"{stem}.pdf")
    if html_preview:
        manifest["stages"]["html"] = "not_run"
    return manifest


def validate_deck_cli(deck_path, *, daily_report=False, template_test=False, config_path=None) -> dict[str, Any]:
    resolved_deck = Path(deck_path).resolve()
    try:
        load_config(config_path, discovery_dir=resolved_deck.parent, include_render_tools=False)
    except Exception as exc:
        return {
            "ok": False,
            "slide_count": 0,
            "daily_report": bool(daily_report),
            "errors": [{"slide": None, "rule": "config", "message": str(exc)}],
        }
    try:
        deck = json.loads(resolved_deck.read_text(encoding="utf-8-sig"))
    except Exception as exc:
        return {
            "ok": False,
            "slide_count": 0,
            "daily_report": bool(daily_report),
            "errors": [{"slide": None, "rule": "input", "message": str(exc)}],
        }
    if not isinstance(deck, dict):
        return {
            "ok": False,
            "slide_count": 0,
            "daily_report": bool(daily_report),
            "errors": [{"slide": None, "rule": "input", "message": "Deck JSON root must be an object"}],
        }
    raw_slides = deck.get("slides") if isinstance(deck.get("slides"), list) else []
    slide_count = len(raw_slides)
    strict_density = bool(daily_report or deck.get("strict_density"))
    try:
        if deck.get("template_spec"):
            if deck.get("profile_path"):
                raise DeckValidationError("Choose template_spec or profile_path, not both", rule="template_conflict")
            spec_path = Path(deck["template_spec"]).expanduser()
            deck["template_spec"] = str((resolved_deck.parent / spec_path).resolve() if not spec_path.is_absolute() else spec_path.resolve())
        elif template_test:
            raise DeckValidationError("--template-test requires template_spec", rule="template_test")
        slides = validate_deck(deck, resolved_deck.parent, daily_report=daily_report, require_archetype=daily_report)
        if deck.get("template_spec"):
            from template_deck import validate_template_deck
            validate_template_deck(deck, slides, Path(deck["template_spec"]),
                                   template_test=template_test, strict_density=strict_density)
        else:
            profile_path = Path(deck.get("profile_path") or PROFILE_PATH).resolve()
            profile = json.loads(profile_path.read_text(encoding="utf-8-sig"))
            base_layout = profile["layout"]
            errors = []
            for index, content in enumerate(slides, 1):
                try:
                    _checked_geometry(deck, content, base_layout, slide_no=index, strict_density=strict_density)
                except DeckValidationError as exc:
                    errors.append({"slide": exc.slide or index, "rule": exc.rule, "message": str(exc)})
                except Exception as exc:
                    errors.append({"slide": index, "rule": "geometry", "message": str(exc)})
            if errors:
                return {"ok": False, "slide_count": len(slides), "daily_report": bool(daily_report), "errors": errors}
        return {"ok": True, "slide_count": len(slides), "daily_report": bool(daily_report), "errors": []}
    except DeckValidationError as exc:
        return {
            "ok": False,
            "slide_count": slide_count,
            "daily_report": bool(daily_report),
            "errors": [{"slide": exc.slide, "rule": exc.rule, "message": str(exc)}],
        }
    except Exception as exc:
        return {
            "ok": False,
            "slide_count": slide_count,
            "daily_report": bool(daily_report),
            "errors": [{"slide": None, "rule": "validation", "message": str(exc)}],
        }


def render(deck_path, output_dir, requested_stem, *, config_path=None, template_test=False,
           daily_report=False, pdf_render=None, html_preview=False, require_archetype=False):
    deck_path, output_dir = Path(deck_path).resolve(), Path(output_dir).resolve()
    if pdf_render is None:
        pdf_render = not daily_report
    pdf_render = pdf_render or template_test
    config = load_config(config_path, discovery_dir=deck_path.parent,
                         include_render_tools=pdf_render or html_preview)
    deck = json.loads(deck_path.read_text(encoding="utf-8-sig"))
    if deck.get("template_spec"):
        spec_path = Path(deck["template_spec"]).expanduser()
        deck["template_spec"] = str((deck_path.parent / spec_path).resolve() if not spec_path.is_absolute() else spec_path.resolve())
    slides = validate_deck(deck, deck_path.parent, daily_report=daily_report, require_archetype=require_archetype)
    output_dir.mkdir(parents=True, exist_ok=True)
    with reserve_stem(output_dir, requested_stem) as stem:
        return render_outputs(deck, slides, deck_path, output_dir, requested_stem, stem,
                              config=config, template_test=template_test,
                              pdf_render=pdf_render, html_preview=html_preview,
                              strict_density=bool(daily_report or deck.get("strict_density")))


def render_outputs(deck, slides, deck_path, output_dir, requested_stem, stem, *, config=None,
                   template_test=False, pdf_render=False, html_preview=False, strict_density=False):
    pdf_render = pdf_render or template_test
    config = config if config is not None else load_config(
        discovery_dir=Path(deck_path).parent, include_render_tools=pdf_render or html_preview)
    manifest = _new_manifest(output_dir, stem, requested_stem, len(slides),
                             [str(s.get("title", "")) for s in slides], config,
                             pdf_render=pdf_render, html_preview=html_preview)
    manifest.update(source_deck=str(deck_path), template_test=template_test)
    manifest["sources"] = [
        {"slide": index, "source": str(item["source"])}
        for index, slide in enumerate(slides, 1)
        for item in [slide, *(block for block in slide.get("blocks", []) if block.get("type") == "table")]
        if item.get("source")
    ]
    speaker_notes = [
        {"slide": index, "notes": str(slide["speaker_notes"]).strip()}
        for index, slide in enumerate(slides, 1)
        if isinstance(slide.get("speaker_notes"), str) and slide["speaker_notes"].strip()
    ]
    if speaker_notes:
        manifest["speaker_notes"] = speaker_notes
    # Read template metadata inside generation so failures still get a stage receipt.
    def generate():
        manifest["template"] = _template_record(deck)
        return make_pptx(deck, slides, Path(manifest["files"]["pptx"]),
                         template_test=template_test, strict_density=strict_density)
    return _run_outputs(manifest, config, generate=generate,
                        template_check=lambda: _check_template(manifest["template"]))


def resume_render(manifest_path, output_dir=None, requested_stem=None, *, config_path=None,
                  pdf_render=None, html_preview=None):
    """Reuse the retained PPTX and resume only an explicitly requested export."""
    manifest_path = Path(manifest_path).resolve()
    previous = json.loads(manifest_path.read_text(encoding="utf-8-sig"))
    if previous.get("schema_version") != 3 or previous.get("failed_stage") not in {"libreoffice", "png", "html"}:
        raise ValueError("--resume-manifest requires a version 3 rendering failure; regenerate or repeat the relevant manual check")
    if html_preview is None:
        html_preview = previous.get("html_preview", bool(previous.get("files", {}).get("html")))
    if pdf_render is None:
        pdf_render = previous.get("pdf_render", bool(previous.get("files", {}).get("pdf")))
    pptx = Path(previous["files"]["pptx"])
    if previous.get("stages", {}).get("pptx") != "passed" or file_hash(pptx) != previous.get("pptx_sha256"):
        raise ValueError("PPTX hash/state changed; regenerate before rendering")
    count = inspect_pptx(pptx, previous["slide_count"])
    explicit = config_path or previous.get("config", {}).get("path")
    discovery = Path(previous.get("source_deck") or manifest_path).parent
    config = load_config(explicit, discovery_dir=discovery,
                         include_render_tools=pdf_render or html_preview)
    root = Path(output_dir).resolve() if output_dir else manifest_path.parent
    root.mkdir(parents=True, exist_ok=True)
    # This is a durable project output, not a private OS temporary directory.
    # Path.mkdir inherits project access on Windows; mkdtemp applies a private ACL.
    for _ in range(20):
        attempt = root / f"lab-render-{uuid.uuid4().hex}"
        try:
            attempt.mkdir()
            break
        except FileExistsError:
            continue
    else:
        raise FileExistsError("Cannot reserve a unique rendering attempt directory")
    stem = requested_stem or previous["requested_stem"]
    stem = choose_stem(attempt, stem)
    manifest = _new_manifest(attempt, stem, stem, count, previous["slide_titles"], config,
                             pdf_render=pdf_render, html_preview=html_preview)
    manifest["files"]["pptx"] = str(pptx)
    for key in ("source_deck", "template", "template_test", "assets", "sources"):
        if key in previous:
            manifest[key] = previous[key]
    manifest["resumed_from"] = str(manifest_path)
    return _run_outputs(manifest, config, expected_pptx_sha256=previous["pptx_sha256"])


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    inputs = parser.add_mutually_exclusive_group(required=True)
    inputs.add_argument("--deck")
    inputs.add_argument("--resume-manifest")
    parser.add_argument("--output-dir")
    parser.add_argument("--base-name")
    parser.add_argument("--config")
    parser.add_argument("--template-test", action="store_true")
    parser.add_argument("--daily-report", action="store_true",
                        help="Use the daily-report lightweight render path (no LibreOffice by default)")
    parser.add_argument("--validate-only", action="store_true",
                        help="Validate deck structure, density gates, and layout fit without writing PPTX")
    pdf = parser.add_mutually_exclusive_group()
    pdf.add_argument("--pdf-render", dest="pdf_render", action="store_true",
                     help="Explicitly export PDF and inspection PNGs through LibreOffice")
    pdf.add_argument("--no-pdf-render", dest="pdf_render", action="store_false",
                     help="Skip PDF export when resuming an older failed export")
    previews = parser.add_mutually_exclusive_group()
    previews.add_argument("--html-preview", dest="html_preview", action="store_true",
                          help="Also generate an HTML viewer of the rendered PPTX pages")
    previews.add_argument("--no-html-preview", dest="html_preview", action="store_false",
                          help="Disable HTML output, including when resuming an HTML-enabled attempt")
    parser.set_defaults(pdf_render=None)
    parser.set_defaults(html_preview=None)
    parser.epilog = "PDF, HTML and LibreOffice rendering are opt-in. Resume inherits prior export settings unless overridden."
    args = parser.parse_args(argv)
    if args.validate_only:
        forbidden = [
            flag for flag, active in (
                ("--resume-manifest", args.resume_manifest is not None),
                ("--output-dir", args.output_dir is not None),
                ("--base-name", args.base_name is not None),
                ("--pdf-render/--no-pdf-render", args.pdf_render is not None),
                ("--html-preview/--no-html-preview", args.html_preview is not None),
            ) if active
        ]
        if forbidden:
            parser.error(f"--validate-only cannot be combined with {', '.join(forbidden)}")
        report = validate_deck_cli(args.deck, daily_report=args.daily_report,
                                   template_test=args.template_test, config_path=args.config)
        emit_json(report)
        return 0 if report["ok"] else 1
    if args.deck and (not args.output_dir or not args.base_name):
        parser.error("--deck requires --output-dir and --base-name")
    if args.resume_manifest and args.template_test:
        parser.error("--template-test is only valid with --deck")
    if args.resume_manifest and args.daily_report:
        parser.error("--daily-report is only valid with --deck; resume inherits the manifest settings")
    try:
        if args.resume_manifest:
            result = resume_render(args.resume_manifest, args.output_dir, args.base_name,
                                   config_path=args.config, pdf_render=args.pdf_render,
                                   html_preview=args.html_preview)
        else:
            result = render(args.deck, args.output_dir, args.base_name,
                            config_path=args.config, template_test=args.template_test,
                            daily_report=args.daily_report, pdf_render=args.pdf_render,
                            html_preview=args.html_preview is True,
                            require_archetype=args.daily_report)
        emit_json(result)
        return 0
    except RenderFailure as exc:
        emit_json(exc.manifest)
        return 1
    except Exception as exc:
        emit_json({"ok": False, "error": str(exc), "failed_stage": "input"})
        return 1


if __name__ == "__main__":
    sys.exit(main())

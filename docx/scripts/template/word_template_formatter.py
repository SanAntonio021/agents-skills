#!/usr/bin/env python
"""Extract and apply Word template formatting through Microsoft Word COM."""

from __future__ import annotations

import argparse
import json
import re
import sys
import tempfile
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

if __name__ == "__main__":
    sys.dont_write_bytecode = True

import word_constants as constants
from office_com_guard import add_office_com_argument, word_application

SKILL_ROOT = Path(__file__).resolve().parents[2]
TEMPLATE_ASSETS_DIR = SKILL_ROOT / "assets" / "template"
TEMPLATE_REFERENCES_DIR = SKILL_ROOT / "references" / "template"
TEMPLATE_TMP_DIR = SKILL_ROOT / "tmp" / "template"
DEFAULT_TEMPLATE_PATH = TEMPLATE_ASSETS_DIR / "default-template.docx"
DEFAULT_PROFILE_PATH = TEMPLATE_ASSETS_DIR / "default-template.style-profile.json"
DEFAULT_REPORT_PATH = TEMPLATE_REFERENCES_DIR / "default-template-profile.md"
WORK_TEMPLATE_PATH = TEMPLATE_ASSETS_DIR / "work-summary-template.docx"
WORK_PROFILE_PATH = TEMPLATE_ASSETS_DIR / "work-summary-template.style-profile.json"
WORK_REPORT_PATH = TEMPLATE_REFERENCES_DIR / "work-summary-template-profile.md"
MASTER_TEMPLATE_PATH = TEMPLATE_ASSETS_DIR / "master-default-template.docx"
MASTER_PROFILE_PATH = TEMPLATE_ASSETS_DIR / "master-default-template.style-profile.json"
MASTER_REPORT_PATH = TEMPLATE_REFERENCES_DIR / "master-default-template-profile.md"
QIYE_SHENBAO_TEMPLATE_PATH = TEMPLATE_ASSETS_DIR / "qiye-shenbao-template.docx"
QIYE_SHENBAO_PROFILE_PATH = (
    TEMPLATE_ASSETS_DIR / "qiye-shenbao-template.style-profile.json"
)
QIYE_SHENBAO_REPORT_PATH = (
    TEMPLATE_REFERENCES_DIR / "qiye-shenbao-template-profile.md"
)
# Fall back only after checking explicit template, preset and profile arguments.
DEFAULT_PRESET = "tongyong-moren"
PRESET_PATHS = {
    "tongyong-moren": {
        "template": MASTER_TEMPLATE_PATH,
        "profile": MASTER_PROFILE_PATH,
        "report": MASTER_REPORT_PATH,
    },
    "jishu-zongjie": {
        "template": DEFAULT_TEMPLATE_PATH,
        "profile": DEFAULT_PROFILE_PATH,
        "report": DEFAULT_REPORT_PATH,
    },
    "gongzuo-zongjie": {
        "template": WORK_TEMPLATE_PATH,
        "profile": WORK_PROFILE_PATH,
        "report": WORK_REPORT_PATH,
    },
    "qiye-shenbao": {
        "template": QIYE_SHENBAO_TEMPLATE_PATH,
        "profile": QIYE_SHENBAO_PROFILE_PATH,
        "report": QIYE_SHENBAO_REPORT_PATH,
    },
}
for _profile_stem in (
    "funding-usage-report",
    "node-eval-opinion",
    "technical-summary-self-eval",
    "test-outline-review-opinion",
    "third-party-test-opinion-expert",
    "third-party-test-opinion-org",
):
    PRESET_PATHS[_profile_stem] = {
        "template": TEMPLATE_ASSETS_DIR / f"{_profile_stem}.docx",
        "profile": TEMPLATE_ASSETS_DIR / f"{_profile_stem}.style-profile.json",
        "report": TEMPLATE_REFERENCES_DIR / f"{_profile_stem}-profile.md",
    }

PRESET_ALIASES = {
    "default": "tongyong-moren",
    "master-default": "tongyong-moren",
    "technical-summary": "jishu-zongjie",
    "work-summary": "gongzuo-zongjie",
}


STYLE_TYPE_MAP = {
    1: "paragraph",
    2: "character",
    3: "table",
    4: "list",
}
STYLE_TYPE_IDS = {value: key for key, value in STYLE_TYPE_MAP.items()}

BUILTIN_STYLE_IDS = {
    "normal": -1,
    "heading_1": -2,
    "heading_2": -3,
    "heading_3": -4,
    "heading_4": -5,
    "heading_5": -6,
    "heading_6": -7,
    "heading_7": -8,
    "heading_8": -9,
    "heading_9": -10,
    "toc_1": -20,
    "toc_2": -21,
    "toc_3": -22,
    "caption": -35,
    "title": -63,
    "body_text": -67,
    "subtitle": -75,
    "strong": -88,
    "emphasis": -89,
    "list_paragraph": -180,
    "quote": -181,
    "intense_quote": -182,
}

PAGE_SETUP_FIELDS = [
    "TopMargin",
    "BottomMargin",
    "LeftMargin",
    "RightMargin",
    "HeaderDistance",
    "FooterDistance",
    "Gutter",
    "PageWidth",
    "PageHeight",
    "Orientation",
    "MirrorMargins",
    "DifferentFirstPageHeaderFooter",
    "OddAndEvenPagesHeaderFooter",
    "SectionStart",
]

PROFILE_PAGE_SETUP_FIELDS = (
    ("PageWidth", "page_width_pt", False),
    ("PageHeight", "page_height_pt", False),
    ("TopMargin", "top_margin_pt", False),
    ("BottomMargin", "bottom_margin_pt", False),
    ("LeftMargin", "left_margin_pt", False),
    ("RightMargin", "right_margin_pt", False),
    ("HeaderDistance", "header_distance_pt", False),
    ("FooterDistance", "footer_distance_pt", False),
    ("Gutter", "gutter_pt", False),
    ("Orientation", "orientation", False),
    ("MirrorMargins", "mirror_margins", True),
    ("DifferentFirstPageHeaderFooter", "different_first_page", True),
    ("OddAndEvenPagesHeaderFooter", "odd_even_headers", True),
    ("SectionStart", "section_start", False),
)

PROFILE_FONT_FIELDS = (
    ("Name", "name", False),
    ("NameAscii", "name_ascii", False),
    ("NameFarEast", "name_far_east", False),
    ("Size", "size_pt", False),
    ("Bold", "bold", True),
    ("Italic", "italic", True),
    ("Underline", "underline", False),
    ("AllCaps", "all_caps", True),
    ("SmallCaps", "small_caps", True),
    ("Color", "color_value", False),
)

PROFILE_PARAGRAPH_FIELDS = (
    ("Alignment", "alignment", False),
    ("LeftIndent", "left_indent_pt", False),
    ("RightIndent", "right_indent_pt", False),
    ("FirstLineIndent", "first_line_indent_pt", False),
    ("SpaceBefore", "space_before_pt", False),
    ("SpaceAfter", "space_after_pt", False),
    ("LineSpacingRule", "line_spacing_rule", False),
    ("LineSpacing", "line_spacing_pt", False),
    ("KeepTogether", "keep_together", True),
    ("KeepWithNext", "keep_with_next", True),
    ("PageBreakBefore", "page_break_before", True),
    ("WidowControl", "widow_control", True),
    ("OutlineLevel", "outline_level", False),
)

SPECIAL_BODY_SKIP_TOKENS = (
    "toc",
    "caption",
    "header",
    "footer",
    "footnote",
    "endnote",
    "index",
    "quote",
    "comment",
    "\u76ee\u5f55",
    "\u56fe\u6ce8",
    "\u8868\u6ce8",
    "\u9875\u7709",
    "\u9875\u811a",
    "\u811a\u6ce8",
    "\u5c3e\u6ce8",
    "\u6279\u6ce8",
    "\u5f15\u7528",
)


def canonical_preset_name(preset_name: str) -> str:
    return PRESET_ALIASES.get(preset_name, preset_name)


def preset_arg(value: str) -> str:
    preset_name = canonical_preset_name(value)
    if preset_name not in PRESET_PATHS:
        raise argparse.ArgumentTypeError(
            f"Unknown preset: {value}. Canonical presets: {', '.join(PRESET_PATHS)}."
        )
    return preset_name

BODY_STYLE_TOKENS = (
    "master body",
    "normal",
    "body",
    "body text",
    "list paragraph",
    "gf报告正文",
    "\u6b63\u6587",
    "\u4e3b\u4f53",
    "\u65e0\u95f4\u8ddd",
)

SOURCE_BODY_STYLE_TOKENS = (
    "first paragraph",
    "body text first indent",
    "body text",
    "compact",
    "plain text",
    "\u9996\u6bb5",
)


def normalize_style_name(value: Any) -> str:
    if value is None:
        return ""
    text = str(value).replace("\r", " ").replace("\n", " ").strip()
    return re.sub(r"\s+", " ", text).lower()


def clean_text(value: Any) -> str | None:
    if value is None:
        return None
    text = str(value).replace("\r", " ").replace("\n", " ").strip()
    text = re.sub(r"\s+", " ", text)
    return text or None


def round_number(value: Any) -> float | int | None:
    if value is None or value == "":
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if abs(number - int(number)) < 1e-6:
        return int(number)
    return round(number, 2)


def word_bool(value: Any) -> bool | None:
    if value in (True, -1, 1):
        return True
    if value in (False, 0):
        return False
    return None


def word_color_to_hex(value: Any) -> str | None:
    try:
        color = int(value)
    except (TypeError, ValueError):
        return None
    if color < 0:
        return None
    red = color & 0xFF
    green = (color >> 8) & 0xFF
    blue = (color >> 16) & 0xFF
    return f"#{red:02X}{green:02X}{blue:02X}"


def safe_get(obj: Any, attr: str, default: Any = None) -> Any:
    try:
        return getattr(obj, attr)
    except Exception:
        return default


def style_name(style_ref: Any) -> str | None:
    if style_ref is None:
        return None
    if isinstance(style_ref, str):
        return clean_text(style_ref)
    for attr in ("NameLocal", "Name"):
        value = safe_get(style_ref, attr)
        cleaned = clean_text(value)
        if cleaned:
            return cleaned
    return clean_text(style_ref)


def style_metadata(style_ref: Any) -> dict[str, Any]:
    return {
        "name": style_name(style_ref),
        "normalized_name": normalize_style_name(style_name(style_ref)),
        "built_in": word_bool(safe_get(style_ref, "BuiltIn")),
        "type": STYLE_TYPE_MAP.get(safe_get(style_ref, "Type")),
    }


def iter_collection(collection: Any):
    for index in range(1, collection.Count + 1):
        yield collection(index)


def resolve_style(doc: Any, identifier: Any) -> Any | None:
    if identifier in (None, ""):
        return None
    try:
        return doc.Styles(identifier)
    except Exception:
        return None


def get_builtin_style_name(doc: Any, role: str) -> str | None:
    return style_name(resolve_style(doc, BUILTIN_STYLE_IDS.get(role)))


def collect_used_styles(doc: Any) -> set[str]:
    used: set[str] = set()
    for paragraph in iter_collection(doc.Paragraphs):
        name = style_name(safe_get(paragraph.Range, "Style"))
        if name:
            used.add(name)
    for table in iter_collection(doc.Tables):
        name = style_name(safe_get(table.Range, "Style"))
        if name:
            used.add(name)
    return used


def collect_paragraph_style_counts(doc: Any) -> dict[str, int]:
    counts: dict[str, int] = {}
    for paragraph in iter_collection(doc.Paragraphs):
        name = style_name(safe_get(paragraph.Range, "Style"))
        if name:
            counts[name] = counts.get(name, 0) + 1
    return counts


def extract_font(font_obj: Any) -> dict[str, Any]:
    if font_obj is None:
        return {}
    color = safe_get(font_obj, "Color")
    return {
        "name": clean_text(safe_get(font_obj, "Name")),
        "name_ascii": clean_text(safe_get(font_obj, "NameAscii")),
        "name_far_east": clean_text(safe_get(font_obj, "NameFarEast")),
        "size_pt": round_number(safe_get(font_obj, "Size")),
        "bold": word_bool(safe_get(font_obj, "Bold")),
        "italic": word_bool(safe_get(font_obj, "Italic")),
        "underline": round_number(safe_get(font_obj, "Underline")),
        "all_caps": word_bool(safe_get(font_obj, "AllCaps")),
        "small_caps": word_bool(safe_get(font_obj, "SmallCaps")),
        "color_value": round_number(color),
        "color_hex": word_color_to_hex(color),
    }


def extract_paragraph_format(format_obj: Any) -> dict[str, Any]:
    if format_obj is None:
        return {}
    return {
        "alignment": round_number(safe_get(format_obj, "Alignment")),
        "left_indent_pt": round_number(safe_get(format_obj, "LeftIndent")),
        "right_indent_pt": round_number(safe_get(format_obj, "RightIndent")),
        "first_line_indent_pt": round_number(safe_get(format_obj, "FirstLineIndent")),
        "space_before_pt": round_number(safe_get(format_obj, "SpaceBefore")),
        "space_after_pt": round_number(safe_get(format_obj, "SpaceAfter")),
        "line_spacing_rule": round_number(safe_get(format_obj, "LineSpacingRule")),
        "line_spacing_pt": round_number(safe_get(format_obj, "LineSpacing")),
        "keep_together": word_bool(safe_get(format_obj, "KeepTogether")),
        "keep_with_next": word_bool(safe_get(format_obj, "KeepWithNext")),
        "page_break_before": word_bool(safe_get(format_obj, "PageBreakBefore")),
        "widow_control": word_bool(safe_get(format_obj, "WidowControl")),
        "outline_level": round_number(safe_get(format_obj, "OutlineLevel")),
    }


def extract_page_setup(page_setup: Any) -> dict[str, Any]:
    return {
        "page_width_pt": round_number(safe_get(page_setup, "PageWidth")),
        "page_height_pt": round_number(safe_get(page_setup, "PageHeight")),
        "top_margin_pt": round_number(safe_get(page_setup, "TopMargin")),
        "bottom_margin_pt": round_number(safe_get(page_setup, "BottomMargin")),
        "left_margin_pt": round_number(safe_get(page_setup, "LeftMargin")),
        "right_margin_pt": round_number(safe_get(page_setup, "RightMargin")),
        "header_distance_pt": round_number(safe_get(page_setup, "HeaderDistance")),
        "footer_distance_pt": round_number(safe_get(page_setup, "FooterDistance")),
        "gutter_pt": round_number(safe_get(page_setup, "Gutter")),
        "orientation": round_number(safe_get(page_setup, "Orientation")),
        "mirror_margins": word_bool(safe_get(page_setup, "MirrorMargins")),
        "different_first_page": word_bool(
            safe_get(page_setup, "DifferentFirstPageHeaderFooter")
        ),
        "odd_even_headers": word_bool(
            safe_get(page_setup, "OddAndEvenPagesHeaderFooter")
        ),
        "section_start": round_number(safe_get(page_setup, "SectionStart")),
    }


def extract_style_entry(style_obj: Any) -> dict[str, Any]:
    entry = {
        "name": style_name(style_obj),
        "type": STYLE_TYPE_MAP.get(safe_get(style_obj, "Type")),
        "built_in": word_bool(safe_get(style_obj, "BuiltIn")),
        "visible": word_bool(safe_get(style_obj, "Visible")),
        "in_use": word_bool(safe_get(style_obj, "InUse")),
        "base_style": style_name(safe_get(style_obj, "BaseStyle")),
        "next_style": style_name(safe_get(style_obj, "NextParagraphStyle")),
        "font": extract_font(safe_get(style_obj, "Font")),
    }
    if entry["type"] == "paragraph":
        entry["paragraph"] = extract_paragraph_format(safe_get(style_obj, "ParagraphFormat"))
    return entry


def find_style_by_tokens(doc: Any, tokens: tuple[str, ...]) -> str | None:
    styles_by_name: dict[str, str] = {}
    for style_obj in iter_collection(doc.Styles):
        name = style_name(style_obj)
        normalized_name = normalize_style_name(name)
        if normalized_name and normalized_name not in styles_by_name:
            styles_by_name[normalized_name] = name
    for token in tokens:
        match = styles_by_name.get(normalize_style_name(token))
        if match:
            return match
    return None


def choose_body_style(doc: Any, paragraph_style_counts: dict[str, int]) -> str | None:
    normalized_counts: dict[str, int] = {}
    canonical_names: dict[str, str] = {}
    for name, count in paragraph_style_counts.items():
        normalized_name = normalize_style_name(name)
        normalized_counts[normalized_name] = normalized_counts.get(normalized_name, 0) + count
        canonical_names.setdefault(normalized_name, name)

    best_name = None
    best_count = -1
    for token in BODY_STYLE_TOKENS:
        normalized_token = normalize_style_name(token)
        count = normalized_counts.get(normalized_token, 0)
        if count > best_count and count > 0:
            best_name = canonical_names.get(normalized_token)
            best_count = count

    return (
        best_name
        or get_builtin_style_name(doc, "normal")
        or get_builtin_style_name(doc, "body_text")
        or find_style_by_tokens(doc, BODY_STYLE_TOKENS)
    )


def build_recommended_map(doc: Any, paragraph_style_counts: dict[str, int]) -> dict[str, Any]:
    recommended: dict[str, Any] = {}
    for role in (
        "title",
        "subtitle",
        "normal",
        "body_text",
        "list_paragraph",
        "caption",
        "toc_1",
        "toc_2",
        "toc_3",
    ):
        name = get_builtin_style_name(doc, role)
        if name:
            recommended[role] = name
    for level in range(1, 10):
        role = f"heading_{level}"
        name = get_builtin_style_name(doc, role)
        if name:
            recommended[role] = name
    recommended["body"] = choose_body_style(doc, paragraph_style_counts)
    return recommended


def build_profile(doc: Any, template_path: Path, include_all_styles: bool) -> dict[str, Any]:
    used_styles = collect_used_styles(doc)
    used_normalized = {normalize_style_name(name) for name in used_styles}
    paragraph_style_counts = collect_paragraph_style_counts(doc)
    recommended_map = build_recommended_map(doc, paragraph_style_counts)
    selected_normalized = set(used_normalized)
    selected_normalized.update(
        normalize_style_name(name) for name in recommended_map.values() if name
    )

    styles: list[dict[str, Any]] = []
    for style_obj in iter_collection(doc.Styles):
        entry = extract_style_entry(style_obj)
        normalized_name = normalize_style_name(entry["name"])
        if not include_all_styles:
            if entry["built_in"] is not False and normalized_name not in selected_normalized:
                continue
        styles.append(entry)

    styles.sort(
        key=lambda item: (
            item.get("type") or "",
            0 if item.get("built_in") else 1,
            normalize_style_name(item.get("name")),
        )
    )

    return {
        "template": str(template_path),
        "generated_at_utc": datetime.now(UTC).isoformat(),
        "document": {
            "page_setup": extract_page_setup(doc.Sections(1).PageSetup),
            "style_count": len(styles),
        },
        "recommended_map": recommended_map,
        "styles": styles,
    }


def format_points(value: Any) -> str:
    if value is None:
        return "-"
    try:
        inches = float(value) / 72.0
    except (TypeError, ValueError):
        return str(value)
    return f"{value} 磅（{inches:.2f} 英寸）"


def paragraph_summary(paragraph: dict[str, Any]) -> str:
    alignments = {0: "左对齐", 1: "居中", 2: "右对齐", 3: "两端对齐", 4: "分散对齐"}
    line_rules = {0: "单倍行距", 1: "1.5 倍行距", 2: "双倍行距", 3: "最小值", 4: "固定值", 5: "多倍行距"}
    parts = []
    if paragraph.get("alignment") is not None:
        value = paragraph["alignment"]
        parts.append(f"对齐方式：{alignments.get(value, value)}")
    if paragraph.get("space_before_pt") is not None:
        parts.append(f"段前：{paragraph['space_before_pt']} 磅")
    if paragraph.get("space_after_pt") is not None:
        parts.append(f"段后：{paragraph['space_after_pt']} 磅")
    if paragraph.get("line_spacing_rule") is not None:
        value = paragraph["line_spacing_rule"]
        parts.append(f"行距规则：{line_rules.get(value, value)}")
    if paragraph.get("line_spacing_pt") is not None:
        parts.append(f"行距：{paragraph['line_spacing_pt']} 磅")
    if paragraph.get("first_line_indent_pt") is not None:
        parts.append(f"首行缩进：{paragraph['first_line_indent_pt']} 磅")
    return "；".join(parts) or "未记录"


def font_summary(font: dict[str, Any]) -> str:
    parts = []
    if font.get("name_far_east"):
        parts.append(f"中文字体：{font['name_far_east']}")
    if font.get("name_ascii"):
        parts.append(f"西文字体：{font['name_ascii']}")
    if not parts and font.get("name"):
        parts.append(f"字体：{font['name']}")
    if font.get("size_pt") is not None:
        parts.append(f"字号：{font['size_pt']} 磅")
    if font.get("bold") is not None:
        parts.append(f"加粗：{'是' if font['bold'] else '否'}")
    if font.get("italic"):
        parts.append("斜体：是")
    if font.get("color_hex"):
        color = font["color_hex"]
        parts.append(f"颜色：黑色（{color}）" if color.upper() == "#000000" else f"颜色：{color}")
    return "；".join(parts) or "未记录"


def report_style_name(name: str | None) -> str:
    if not name:
        return "无"
    labels = {
        "Master Appendix Title": "附录标题",
        "Master Body": "默认正文",
        "Master Body No Indent": "无首行缩进正文",
        "Master Cover Field": "封面信息",
        "Master Cover Footer": "封面底部文字",
        "Master Cover Signature": "封面署名",
        "Master Figure Caption": "图题",
        "Master References Body": "参考文献正文",
        "Master References Title": "参考文献标题",
        "Master Table Caption": "表题",
        "Master Table Text": "表格文字",
        "Master TOC Title": "目录标题",
        "TOC 1": "一级目录",
        "TOC 2": "二级目录",
        "TOC 3": "三级目录",
    }
    return f"{labels[name]}（`{name}`）" if name in labels else f"`{name}`"


def profile_report(profile: dict[str, Any]) -> str:
    page_setup = profile["document"]["page_setup"]
    template = profile["template"]
    template_source = (
        "- 模板来源：公开仓库仅提供样式配置，未附原始示例文档。"
        if template.startswith("<profile-only-template>/")
        else f"- 模板文件：`{template}`"
    )
    roles = {
        "body": "默认正文",
        "body_text": "正文文本",
        "caption": "题注",
        "list_paragraph": "列表段落",
        "normal": "常规段落",
        "subtitle": "副标题",
        "title": "文档标题",
        "toc_1": "一级目录",
        "toc_2": "二级目录",
        "toc_3": "三级目录",
    }
    for level, numeral in enumerate("一二三四五六七八九", start=1):
        roles[f"heading_{level}"] = f"{numeral}级标题"
    style_types = {"paragraph": "段落样式", "character": "字符样式", "table": "表格样式", "list": "列表样式"}
    orientation = page_setup.get("orientation")
    lines = [
        "# Word 模板样式说明",
        "",
        template_source,
        f"- 样式采集时间（UTC）：`{profile['generated_at_utc']}`",
        f"- 样式数量：{profile['document']['style_count']}",
        "",
        "## 页面设置",
        "",
        "| 项目 | 设置 |",
        "| --- | --- |",
        f"| 页面大小（宽 × 高） | {format_points(page_setup.get('page_width_pt'))} × {format_points(page_setup.get('page_height_pt'))} |",
        f"| 页边距 | 上：{format_points(page_setup.get('top_margin_pt'))}；下：{format_points(page_setup.get('bottom_margin_pt'))}；左：{format_points(page_setup.get('left_margin_pt'))}；右：{format_points(page_setup.get('right_margin_pt'))} |",
        f"| 页眉距边界 | {format_points(page_setup.get('header_distance_pt'))} |",
        f"| 页脚距边界 | {format_points(page_setup.get('footer_distance_pt'))} |",
        f"| 页面方向 | { {0: '纵向', 1: '横向'}.get(orientation, orientation if orientation is not None else '未记录')} |",
        "",
        "## 推荐样式对应表",
        "",
        "| 用途 | Word 样式 |",
        "| --- | --- |",
    ]
    for role, style_name_value in sorted(profile["recommended_map"].items()):
        lines.append(f"| {roles.get(role, role)} | {report_style_name(style_name_value)} |")
    lines.extend(["", "样式名称中的英文为 Word 内的原始标识，便于查找和应用。", "", "## 各样式设置", ""])
    for style in profile["styles"]:
        style_type = style.get("type")
        built_in = style.get("built_in")
        lines.extend(
            [
                f"### {report_style_name(style['name'])}",
                "",
                f"- 样式类型：{style_types.get(style_type, style_type or '未记录')}",
                f"- 内置样式：{'是' if built_in is True else '否' if built_in is False else '未记录'}",
                f"- 基于样式：{report_style_name(style.get('base_style'))}",
                f"- 后续段落样式：{report_style_name(style.get('next_style'))}",
                f"- 字体设置：{font_summary(style.get('font') or {})}",
                f"- 段落设置：{paragraph_summary(style.get('paragraph') or {})}",
                "",
            ]
        )
    return "\n".join(lines).strip() + "\n"


def open_document(app: Any, path: Path, read_only: bool) -> Any:
    return app.Documents.Open(
        FileName=str(path),
        ConfirmConversions=False,
        ReadOnly=read_only,
        AddToRecentFiles=False,
        Visible=False,
    )


def profile_word_bool(value: Any) -> int | None:
    if value is True:
        return -1
    if value is False:
        return 0
    return None


def set_word_attr(obj: Any, attr: str, value: Any, *, is_bool: bool = False) -> bool:
    if value is None:
        return False
    if is_bool:
        value = profile_word_bool(value)
        if value is None:
            return False
    try:
        setattr(obj, attr, value)
    except Exception:
        return False
    return True


def ensure_profile_style(doc: Any, entry: dict[str, Any]) -> Any | None:
    style_name_value = clean_text(entry.get("name"))
    if not style_name_value:
        return None
    style = resolve_style(doc, style_name_value)
    if style is not None:
        return style
    style_type = STYLE_TYPE_IDS.get(entry.get("type"), 1)
    try:
        return doc.Styles.Add(style_name_value, style_type)
    except Exception:
        return resolve_style(doc, style_name_value)


def apply_profile_style(doc: Any, entry: dict[str, Any]) -> None:
    font = entry.get("font") or {}
    style = ensure_profile_style(doc, entry)
    if style is None:
        if font.get("color_value") is not None:
            raise RuntimeError(f"Cannot apply font color: style unavailable: {entry.get('name')!r}")
        return

    base_style = clean_text(entry.get("base_style"))
    if base_style:
        set_word_attr(style, "BaseStyle", base_style)

    next_style = clean_text(entry.get("next_style"))
    if next_style:
        set_word_attr(style, "NextParagraphStyle", next_style)

    for attr, key, is_bool in PROFILE_FONT_FIELDS:
        if attr == "Color" and font.get(key) is not None:
            try:
                style.Font.Color = font[key]
                actual_color = style.Font.Color
                if actual_color != font[key]:
                    raise ValueError(f"requested {font[key]!r}, read back {actual_color!r}")
            except Exception as exc:
                raise RuntimeError(
                    f"Failed to apply font color for style {entry.get('name')!r}: {exc}"
                ) from exc
            continue
        set_word_attr(style.Font, attr, font.get(key), is_bool=is_bool)

    if entry.get("type") == "paragraph":
        paragraph = entry.get("paragraph") or {}
        for attr, key, is_bool in PROFILE_PARAGRAPH_FIELDS:
            set_word_attr(style.ParagraphFormat, attr, paragraph.get(key), is_bool=is_bool)


def apply_profile_page_setup(doc: Any, profile: dict[str, Any]) -> int:
    page_setup_payload = (profile.get("document") or {}).get("page_setup") or {}
    page_setup = doc.Sections(1).PageSetup
    applied = 0
    for attr, key, is_bool in PROFILE_PAGE_SETUP_FIELDS:
        if set_word_attr(page_setup, attr, page_setup_payload.get(key), is_bool=is_bool):
            applied += 1
    return applied


def load_profile(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


def remove_temporary_file(path: Path, *, attempts: int = 20) -> None:
    """Delete a Word-owned temporary file after COM shutdown releases it."""

    if not path.exists():
        return
    for attempt in range(attempts):
        try:
            path.unlink()
            return
        except PermissionError:
            if attempt == attempts - 1:
                raise
            time.sleep(0.25)


def materialize_template_from_profile(app: Any, profile: dict[str, Any], label: str) -> Path:
    tmp_dir = TEMPLATE_TMP_DIR
    tmp_dir.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(
        prefix=f"{label}-",
        suffix=".docx",
        dir=tmp_dir,
        delete=False,
    ) as handle:
        temp_path = Path(handle.name)
    if temp_path.exists():
        temp_path.unlink()

    doc = app.Documents.Add()
    try:
        apply_profile_page_setup(doc, profile)
        for entry in profile.get("styles") or []:
            ensure_profile_style(doc, entry)
        for entry in profile.get("styles") or []:
            apply_profile_style(doc, entry)
        doc.SaveAs2(
            FileName=str(temp_path),
            FileFormat=getattr(constants, "wdFormatXMLDocument", 12),
            AddToRecentFiles=False,
        )
    finally:
        doc.Close(False)
    return temp_path


def paragraph_text(paragraph: Any) -> str:
    raw = safe_get(paragraph.Range, "Text", "") or ""
    return raw.replace("\r", "").replace("\x07", "").strip()


def paragraph_is_list(paragraph: Any) -> bool:
    list_type = safe_get(safe_get(paragraph.Range, "ListFormat"), "ListType")
    return list_type not in (None, 0, constants.wdListNoNumbering)


def paragraph_in_table(paragraph: Any) -> bool:
    tables = safe_get(paragraph.Range, "Tables")
    return bool(tables and tables.Count > 0)


def heading_level_from_paragraph(paragraph: Any, heading_names: dict[int, str]) -> int | None:
    style_info = style_metadata(safe_get(paragraph.Range, "Style"))
    current_name = style_info["normalized_name"]
    for level, style_name_value in heading_names.items():
        if current_name and current_name == normalize_style_name(style_name_value):
            return level
    match = re.search(r"(heading|\u6807\u9898)\s*([1-9])", current_name)
    if match:
        return int(match.group(2))
    outline_level = safe_get(paragraph, "OutlineLevel")
    try:
        level = int(outline_level)
    except (TypeError, ValueError):
        return None
    return level if 1 <= level <= 9 else None


WORD_UNDEFINED = 9999999


def clear_direct_formatting(range_obj: Any) -> int:
    cleared = 0
    for method_name in ("ClearCharacterDirectFormatting", "ClearParagraphDirectFormatting"):
        method = safe_get(range_obj, method_name)
        if callable(method):
            try:
                method()
                cleared += 1
            except Exception:
                pass
    return cleared


def _paragraph_content_bounds(paragraph: Any) -> tuple[int, int] | None:
    rng = safe_get(paragraph, "Range")
    if rng is None:
        return None
    start = safe_get(rng, "Start")
    end = safe_get(rng, "End")
    if not isinstance(start, int) or not isinstance(end, int) or end <= start:
        return None
    raw = safe_get(rng, "Text", "") or ""
    if raw.endswith("\r") or raw.endswith("\x07"):
        end -= 1
    if end <= start:
        return None
    return start, end


def _find_direct_format_spans(
    doc: Any,
    start: int,
    end: int,
    attr: str,
) -> list[tuple[int, int]]:
    doc_range = safe_get(doc, "Range")
    if not callable(doc_range):
        return []
    spans: list[tuple[int, int]] = []
    cursor = start
    max_iterations = max(1, (end - start) + 1)
    for _ in range(max_iterations):
        if cursor >= end:
            break
        try:
            search_range = doc_range(cursor, end)
            finder = search_range.Find
            finder.ClearFormatting()
            finder.Text = ""
            finder.Forward = True
            finder.Wrap = 0  # wdFindStop
            finder.Format = True
            setattr(finder.Font, attr, True)
            matched = bool(finder.Execute())
        except Exception:
            return spans
        if not matched:
            break
        match_start = safe_get(search_range, "Start")
        match_end = safe_get(search_range, "End")
        if (
            not isinstance(match_start, int)
            or not isinstance(match_end, int)
            or match_start >= end
            or match_end <= cursor
        ):
            break
        clipped_start = max(match_start, cursor)
        clipped_end = min(match_end, end)
        if clipped_end > clipped_start:
            spans.append((clipped_start - start, clipped_end - start))
        cursor = clipped_end
    return spans


def capture_explicit_body_emphasis(
    doc: Any,
    paragraph: Any,
    source_style: Any,
) -> dict[str, list[tuple[int, int]]]:
    """Capture explicit Bold/Italic spans that Word may clear on style reassignment."""
    bounds = _paragraph_content_bounds(paragraph)
    if bounds is None:
        return {}
    start, end = bounds
    doc_range = safe_get(doc, "Range")
    if not callable(doc_range):
        return {}
    try:
        content_range = doc_range(start, end)
        content_font = safe_get(content_range, "Font")
    except Exception:
        return {}
    if content_font is None:
        return {}

    source_font = safe_get(source_style, "Font")
    captured: dict[str, list[tuple[int, int]]] = {}
    for attr in ("Bold", "Italic"):
        if word_bool(safe_get(source_font, attr)) is True:
            continue
        state = safe_get(content_font, attr)
        if word_bool(state) is True:
            captured[attr] = [(0, end - start)]
        elif state == WORD_UNDEFINED:
            spans = _find_direct_format_spans(doc, start, end, attr)
            if spans:
                captured[attr] = spans
    return captured


def restore_explicit_body_emphasis(
    doc: Any,
    paragraph: Any,
    captured: dict[str, list[tuple[int, int]]],
    target_style: Any,
) -> None:
    if not captured:
        return
    bounds = _paragraph_content_bounds(paragraph)
    if bounds is None:
        return
    start, end = bounds
    doc_range = safe_get(doc, "Range")
    if not callable(doc_range):
        return
    try:
        content_range = doc_range(start, end)
        content_font = safe_get(content_range, "Font")
    except Exception:
        return
    if content_font is None:
        return

    target_font = safe_get(target_style, "Font")
    for attr, spans in captured.items():
        if word_bool(safe_get(target_font, attr)) is True:
            continue
        if word_bool(safe_get(content_font, attr)) is not False:
            continue
        for rel_start, rel_end in spans:
            span_start = start + rel_start
            span_end = min(start + rel_end, end)
            if span_end <= span_start:
                continue
            try:
                span_range = doc_range(span_start, span_end)
                setattr(span_range.Font, attr, True)
            except Exception:
                continue


def should_assign_title(
    paragraph: Any,
    style_info: dict[str, Any],
    title_mode: str,
    body_like_names: set[str],
    first_heading_seen: bool,
) -> bool:
    if first_heading_seen or title_mode == "skip":
        return False
    text = paragraph_text(paragraph)
    if not text or paragraph_in_table(paragraph) or paragraph_is_list(paragraph):
        return False
    if title_mode == "first-paragraph":
        return True
    return len(text) <= 120 and (
        not style_info["normalized_name"]
        or style_info["normalized_name"] in body_like_names
    )


def should_apply_body_style(
    paragraph: Any,
    style_info: dict[str, Any],
    body_like_names: set[str],
    special_names: set[str],
) -> bool:
    text = paragraph_text(paragraph)
    if not text:
        return False
    if paragraph_in_table(paragraph) or paragraph_is_list(paragraph):
        return False
    current_name = style_info["normalized_name"]
    if any(token in current_name for token in SPECIAL_BODY_SKIP_TOKENS):
        return False
    if current_name in special_names:
        return False
    if style_info["built_in"] is False and current_name and current_name not in body_like_names:
        return False
    return True


def apply_page_setup(template_doc: Any, target_doc: Any, page_scope: str) -> dict[str, Any]:
    source_setup = template_doc.Sections(1).PageSetup
    if page_scope == "first-section":
        target_sections = [target_doc.Sections(1)]
    else:
        target_sections = list(iter_collection(target_doc.Sections))

    applied_fields = 0
    for section in target_sections:
        target_setup = section.PageSetup
        for field_name in PAGE_SETUP_FIELDS:
            value = safe_get(source_setup, field_name)
            if value is None:
                continue
            try:
                setattr(target_setup, field_name, value)
                applied_fields += 1
            except Exception:
                continue
    return {
        "sections_updated": len(target_sections),
        "page_setup_fields_applied": applied_fields,
    }


def build_apply_style_map(
    doc: Any,
    profile: dict[str, Any],
    body_style_override: str | None,
    title_style_override: str | None,
) -> dict[str, Any]:
    recommended = dict(profile.get("recommended_map") or {})
    if body_style_override:
        recommended["body"] = body_style_override
    if title_style_override:
        recommended["title"] = title_style_override

    body_like_names = {
        normalize_style_name(recommended.get("normal")),
        normalize_style_name(recommended.get("body_text")),
        normalize_style_name(recommended.get("body")),
        normalize_style_name(recommended.get("list_paragraph")),
        normalize_style_name(find_style_by_tokens(doc, ("No Spacing", "\u65e0\u95f4\u8ddd"))),
    }
    for token in SOURCE_BODY_STYLE_TOKENS:
        body_like_names.add(normalize_style_name(find_style_by_tokens(doc, (token,))))
    body_like_names.discard("")

    heading_names = {}
    for level in range(1, 10):
        style_name_value = recommended.get(f"heading_{level}")
        if not style_name_value:
            style_name_value = get_builtin_style_name(doc, f"heading_{level}")
        if style_name_value:
            heading_names[level] = style_name_value

    special_names = {
        normalize_style_name(recommended.get("title")),
        normalize_style_name(recommended.get("subtitle")),
        normalize_style_name(recommended.get("caption")),
        normalize_style_name(recommended.get("toc_1")),
        normalize_style_name(recommended.get("toc_2")),
        normalize_style_name(recommended.get("toc_3")),
    }
    special_names.update(normalize_style_name(name) for name in heading_names.values())
    special_names.discard("")

    return {
        "title": recommended.get("title"),
        "body": recommended.get("body"),
        "headings": heading_names,
        "body_like_names": body_like_names,
        "special_names": special_names,
    }


def apply_styles_to_document(
    doc: Any,
    style_map: dict[str, Any],
    title_mode: str,
    clear_direct: bool,
) -> dict[str, Any]:
    stats = {
        "title_paragraphs": 0,
        "heading_paragraphs": 0,
        "body_paragraphs": 0,
        "skipped_paragraphs": 0,
        "direct_format_resets": 0,
    }
    first_heading_seen = False
    first_non_empty_seen = False
    body_target_style = resolve_style(doc, style_map.get("body")) if style_map.get("body") else None

    for paragraph in iter_collection(doc.Paragraphs):
        text = paragraph_text(paragraph)
        if not text:
            continue

        source_style = safe_get(paragraph.Range, "Style")
        style_info = style_metadata(source_style)
        heading_level = heading_level_from_paragraph(paragraph, style_map["headings"])
        if heading_level is not None:
            first_heading_seen = True
            target_style = style_map["headings"].get(heading_level)
            if target_style:
                if clear_direct:
                    stats["direct_format_resets"] += clear_direct_formatting(paragraph.Range)
                paragraph.Range.Style = target_style
                stats["heading_paragraphs"] += 1
            continue

        if not first_non_empty_seen and style_map.get("title"):
            if should_assign_title(
                paragraph,
                style_info,
                title_mode,
                style_map["body_like_names"],
                first_heading_seen,
            ):
                if clear_direct:
                    stats["direct_format_resets"] += clear_direct_formatting(paragraph.Range)
                paragraph.Range.Style = style_map["title"]
                stats["title_paragraphs"] += 1
                first_non_empty_seen = True
                continue
        first_non_empty_seen = True

        if style_map.get("body") and should_apply_body_style(
            paragraph,
            style_info,
            style_map["body_like_names"],
            style_map["special_names"],
        ):
            captured_emphasis: dict[str, list[tuple[int, int]]] = {}
            if clear_direct:
                stats["direct_format_resets"] += clear_direct_formatting(paragraph.Range)
            else:
                captured_emphasis = capture_explicit_body_emphasis(doc, paragraph, source_style)
            paragraph.Range.Style = style_map["body"]
            if captured_emphasis:
                restore_explicit_body_emphasis(doc, paragraph, captured_emphasis, body_target_style)
            stats["body_paragraphs"] += 1
        else:
            stats["skipped_paragraphs"] += 1

    return stats


def default_profile_path(template_path: Path) -> Path:
    preset_name = preset_name_for_template(template_path)
    if preset_name:
        return PRESET_PATHS[preset_name]["profile"]
    return template_path.with_name(f"{template_path.stem}.style-profile.json")


def default_report_path(template_path: Path) -> Path:
    preset_name = preset_name_for_template(template_path)
    if preset_name:
        return PRESET_PATHS[preset_name]["report"]
    return template_path.with_name(f"{template_path.stem}.style-profile.md")


def preset_name_for_template(template_path: Path) -> str | None:
    resolved = template_path.resolve()
    for preset_name, preset_paths in PRESET_PATHS.items():
        if resolved == preset_paths["template"].resolve():
            return preset_name
    return None


def resolve_template_path(template_arg: Path | None, preset: str | None) -> Path:
    if template_arg is None:
        preset_name = canonical_preset_name(preset or DEFAULT_PRESET)
        if preset_name not in PRESET_PATHS:
            raise SystemExit(
                f"Unknown preset: {preset_name}. Canonical presets: {', '.join(PRESET_PATHS)}."
            )
        template_path = PRESET_PATHS[preset_name]["template"].resolve()
    else:
        template_path = template_arg.expanduser().resolve()
    if not template_path.exists():
        raise SystemExit(
            f"Template not found: {template_path}. "
            f"Pass --template explicitly or check the preset assets under {TEMPLATE_ASSETS_DIR}."
        )
    if template_path.suffix.lower() != ".docx":
        raise SystemExit(
            f"Template must be a .docx file: {template_path}"
        )
    return template_path


def write_text(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")


def write_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")


def extract_command(args: argparse.Namespace) -> int:
    template_path = resolve_template_path(args.template, args.preset)
    profile_path = (args.profile or default_profile_path(template_path)).resolve()
    report_path = (args.report or default_report_path(template_path)).resolve()

    with word_application(allow_office_com=args.allow_office_com) as app:
        template_doc = open_document(app, template_path, read_only=True)
        try:
            profile = build_profile(template_doc, template_path, args.all_styles)
        finally:
            template_doc.Close(False)

    write_json(profile_path, profile)
    write_text(report_path, profile_report(profile))
    print(f"Profile written: {profile_path}")
    print(f"Report written:  {report_path}")
    print(f"Styles captured: {profile['document']['style_count']}")
    return 0


def save_document(doc: Any, input_path: Path, output_path: Path) -> None:
    output_path.parent.mkdir(parents=True, exist_ok=True)
    if output_path.exists() and output_path.resolve() != input_path.resolve():
        output_path.unlink()
    if output_path.resolve() == input_path.resolve():
        doc.Save()
        return
    doc.SaveAs2(
        FileName=str(output_path),
        FileFormat=getattr(constants, "wdFormatXMLDocument", 12),
        AddToRecentFiles=False,
    )


def load_or_extract_profile(
    template_doc: Any,
    template_path: Path,
    profile_path: Path | None,
) -> dict[str, Any]:
    if profile_path is None:
        auto_profile_path = default_profile_path(template_path)
        if auto_profile_path.exists():
            profile_path = auto_profile_path
    if profile_path:
        return load_profile(profile_path)
    return build_profile(template_doc, template_path, include_all_styles=False)


def require_template_style_import(args: argparse.Namespace) -> None:
    if getattr(args, "allow_template_style_import", False):
        return
    raise SystemExit(
        "Template style import is disabled by default for existing DOCX files. "
        "Use the docx style audit/remap workflow for content edits. Pass "
        "--allow-template-style-import only for a new document or an explicitly "
        "requested whole-document template change."
    )


def apply_command(args: argparse.Namespace) -> int:
    require_template_style_import(args)
    input_path = args.input.resolve()
    output_path = (
        args.output or input_path.with_name(f"{input_path.stem}.formatted.docx")
    ).resolve()
    profile_path = args.profile.resolve() if args.profile else None
    template_path: Path | None = None
    synthesized_template_path: Path | None = None
    preset_name: str | None = None

    if args.template is not None:
        template_path = resolve_template_path(args.template, None)
    elif args.preset or profile_path is None:
        preset_name = canonical_preset_name(args.preset or DEFAULT_PRESET)
        if preset_name not in PRESET_PATHS:
            raise SystemExit(
                f"Unknown preset: {preset_name}. Canonical presets: {', '.join(PRESET_PATHS)}."
            )
        preset_paths = PRESET_PATHS[preset_name]
        candidate_template = preset_paths["template"].resolve()
        if candidate_template.exists():
            template_path = candidate_template
        elif profile_path is None and preset_paths["profile"].exists():
            profile_path = preset_paths["profile"].resolve()

    try:
        with word_application(allow_office_com=args.allow_office_com) as app:
            target_doc = open_document(app, input_path, read_only=False)
            template_doc = None
            try:
                if template_path is None:
                    if profile_path is None:
                        raise SystemExit(
                            "Template not found for the selected preset, and no style profile is available. "
                            "Pass --template explicitly or provide --profile."
                        )
                    profile = load_profile(profile_path)
                    label = preset_name or profile_path.stem
                    synthesized_template_path = materialize_template_from_profile(app, profile, label)
                    template_path = synthesized_template_path
                    template_doc = open_document(app, template_path, read_only=True)
                else:
                    template_doc = open_document(app, template_path, read_only=True)
                    profile = load_or_extract_profile(template_doc, template_path, profile_path)
                target_doc.CopyStylesFromTemplate(str(template_path))
                page_stats = apply_page_setup(template_doc, target_doc, args.page_scope)
                style_map = build_apply_style_map(
                    target_doc,
                    profile,
                    body_style_override=args.body_style,
                    title_style_override=args.title_style,
                )
                style_stats = apply_styles_to_document(
                    target_doc,
                    style_map,
                    title_mode=args.title_mode,
                    clear_direct=args.clear_direct_formatting,
                )
                save_document(target_doc, input_path, output_path)
            finally:
                try:
                    target_doc.Close(False)
                finally:
                    if template_doc is not None:
                        template_doc.Close(False)
    except BaseException as exc:
        if synthesized_template_path is not None:
            try:
                remove_temporary_file(synthesized_template_path)
            except OSError as cleanup_error:
                exc.add_note(f"Temporary template cleanup also failed: {cleanup_error}")
        raise
    else:
        if synthesized_template_path is not None:
            remove_temporary_file(synthesized_template_path)

    print(f"Formatted document written: {output_path}")
    print(
        "Updated sections: {sections_updated}, page fields copied: {page_setup_fields_applied}".format(
            **page_stats
        )
    )
    print(
        "Restyled paragraphs: title={title_paragraphs}, headings={heading_paragraphs}, body={body_paragraphs}, skipped={skipped_paragraphs}, resets={direct_format_resets}".format(
            **style_stats
        )
    )
    return 0


def existing_word_template_path(value: str) -> Path:
    path = Path(value).expanduser().resolve()
    if not path.exists():
        raise argparse.ArgumentTypeError(f"Template not found: {value}")
    if path.suffix.lower() not in {".dot", ".dotm", ".dotx"}:
        raise argparse.ArgumentTypeError(
            f"Native Word template must be a .dot, .dotm, or .dotx file: {value}"
        )
    return path


def apply_native_template_command(args: argparse.Namespace) -> int:
    require_template_style_import(args)
    input_path = args.input.resolve()
    template_path = args.template.resolve()

    with word_application(allow_office_com=args.allow_office_com) as app:
        document = open_document(app, input_path, read_only=False)
        try:
            document.AttachedTemplate = str(template_path)
            document.CopyStylesFromTemplate(str(template_path))
            document.UpdateStylesOnOpen = True
            document.UpdateStyles()
            document.Save()
        finally:
            document.Close(False)

    print(f"Native Word template applied: {input_path}")
    return 0


def existing_docx_path(value: str) -> Path:
    path = Path(value).expanduser()
    if not path.exists():
        raise argparse.ArgumentTypeError(f"Path does not exist: {value}")
    if path.suffix.lower() != ".docx":
        raise argparse.ArgumentTypeError(f"Expected a .docx file: {value}")
    return path


def output_docx_path(value: str) -> Path:
    path = Path(value).expanduser()
    if path.suffix.lower() != ".docx":
        raise argparse.ArgumentTypeError(f"Output must be a .docx file: {value}")
    return path


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Extract Word template formatting and apply it to other DOCX files."
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    extract_parser = subparsers.add_parser("extract", help="Extract template formatting.")
    extract_parser.add_argument(
        "--preset",
        type=preset_arg,
        default=None,
        help=(
            f"Built-in style preset; defaults to {DEFAULT_PRESET} when no formatting source is supplied. "
            f"Canonical presets: {', '.join(PRESET_PATHS)}. "
            "Legacy English aliases are still accepted."
        ),
    )
    extract_parser.add_argument(
        "--template",
        type=Path,
        help=f"Template DOCX path. Overrides --preset when provided.",
    )
    extract_parser.add_argument("--profile", type=Path)
    extract_parser.add_argument("--report", type=Path)
    extract_parser.add_argument(
        "--all-styles",
        action="store_true",
        help="Capture every style instead of only used/core/custom styles.",
    )
    add_office_com_argument(extract_parser)
    extract_parser.set_defaults(func=extract_command)

    apply_parser = subparsers.add_parser("apply", help="Apply template formatting.")
    apply_parser.add_argument(
        "--preset",
        type=preset_arg,
        default=None,
        help=(
            f"Built-in style preset; defaults to {DEFAULT_PRESET} when no formatting source is supplied. "
            f"Canonical presets: {', '.join(PRESET_PATHS)}. "
            "Legacy English aliases are still accepted."
        ),
    )
    apply_parser.add_argument(
        "--template",
        type=Path,
        help=f"Template DOCX path. Overrides --preset when provided.",
    )
    apply_parser.add_argument("--input", required=True, type=existing_docx_path)
    apply_parser.add_argument("--output", type=output_docx_path)
    apply_parser.add_argument("--profile", type=Path)
    apply_parser.add_argument(
        "--title-mode",
        choices=("auto", "first-paragraph", "skip"),
        default="auto",
        help="How to assign the template title style.",
    )
    apply_parser.add_argument(
        "--page-scope",
        choices=("all-sections", "first-section"),
        default="all-sections",
        help="Where to copy page setup values.",
    )
    apply_parser.add_argument(
        "--clear-direct-formatting",
        action="store_true",
        help="Clear paragraph and character direct formatting before styling.",
    )
    apply_parser.add_argument(
        "--body-style",
        help="Override the detected body style name.",
    )
    apply_parser.add_argument(
        "--title-style",
        help="Override the detected title style name.",
    )
    apply_parser.add_argument(
        "--allow-template-style-import",
        action="store_true",
        help=(
            "Confirm that this is a new document or an explicitly requested "
            "whole-document template change."
        ),
    )
    add_office_com_argument(apply_parser)
    apply_parser.set_defaults(func=apply_command)

    native_parser = subparsers.add_parser(
        "apply-native-template",
        help="Apply a DOT, DOTM, or DOTX template to an existing DOCX file.",
    )
    native_parser.add_argument("--input", required=True, type=existing_docx_path)
    native_parser.add_argument(
        "--template",
        required=True,
        type=existing_word_template_path,
    )
    native_parser.add_argument(
        "--allow-template-style-import",
        action="store_true",
        help=(
            "Confirm that this is a new document or an explicitly requested "
            "whole-document template change."
        ),
    )
    add_office_com_argument(native_parser)
    native_parser.set_defaults(func=apply_native_template_command)

    return parser


def main() -> int:
    parser = build_parser()
    args = parser.parse_args()
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())

#!/usr/bin/env python3
"""IEEE paper schematic PPTX drafting, inspection, and format-only patching.

Workflow:
  1. ``build``   -- Generate a clean, 1:1 physical-scale (IEEE single/double column
                    or custom width) native editable PPTX draft from JSON, with
                    native glued connectors (``p:cxnSp``) attached to verified
                    top-level shapes (``p:sp``), rich text runs (sub/superscript,
                    bold/italic), and independent picture layers.
  2. ``inspect`` -- Read-only audit of shape IDs, bounds, connector endpoints,
                    dangling connectors, out-of-canvas objects, and effective
                    printed font sizes at the target publication width.
  3. ``format``  -- Conservative ``lxml`` format-only patcher for user-edited PPTX
                    files. Updates explicitly requested typography, stroke, fill,
                    or arrow properties on explicitly selected targets while
                    proving exact object geometry invariance (x, y, cx, cy, rot,
                    flipH, flipV) and keeping untouched package part contents
                    byte-identical (ZIP container is repacked).

Run with the Python interpreter selected by ``pptx/scripts/python_runtime_preflight.py``
(requires ``lxml`` and ``python-pptx``). Invoke installed copies with ``python -B``
so ``__pycache__`` does not pollute runtime verification.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import re
import sys
import tempfile
import zipfile
from io import BytesIO
from pathlib import Path
from typing import Any

from lxml import etree as ET
from pptx import Presentation
from pptx.util import Emu


# ---------------------------------------------------------------------------
# Constants & OOXML namespaces
# ---------------------------------------------------------------------------

EMU_PER_INCH = 914400
EMU_PER_PT = 12700
EMU_PER_MM = 36000  # Exact: 914400 / 25.4
MM_PER_INCH = 25.4

# ECMA-376 / PowerPoint numeric limits
MIN_FONT_PT = 1.0
MAX_FONT_PT = 4000.0  # ST_TextFontSize max = 400000 (1/100 pt)
MIN_FONT_SZ = 100
MAX_FONT_SZ = 400000
MIN_STROKE_PT = 0.1
MAX_STROKE_PT = 1584.0  # ST_LineWidth max = 20116800 EMU
MIN_COORD_EMU = -27273042329600  # ST_Coordinate minInclusive (dml-main.xsd)
MAX_COORD_EMU = 27273042316900  # ST_Coordinate maxInclusive (dml-main.xsd)
MIN_SLIDE_EMU = EMU_PER_INCH  # 1.0 in
MAX_SLIDE_EMU = 56 * EMU_PER_INCH  # 56.0 in PowerPoint max page dimension

IEEE_PRESETS_IN: dict[str, tuple[float, float]] = {
    "ieee-single": (3.5, 2.2),
    "ieee-double": (7.16, 3.2),
}

NS_P = "http://schemas.openxmlformats.org/presentationml/2006/main"
NS_A = "http://schemas.openxmlformats.org/drawingml/2006/main"
NS_R = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
NS_PKG_REL = "http://schemas.openxmlformats.org/package/2006/relationships"
NS_XML = "http://www.w3.org/XML/1998/namespace"

NS = {"p": NS_P, "a": NS_A, "r": NS_R}

# Verified ECMA-376 / Microsoft PowerPoint connection site indices
# (top, left, bottom, right) on unrotated, unflipped top-level p:sp shapes.
# Note: ``ellipse`` has 8 connection sites (0=top, 1=top-left, 2=left,
# 3=bottom-left, 4=bottom, 5=bottom-right, 6=right, 7=top-right).
GLUE_PRESET_SITES: dict[str, dict[str, int]] = {
    "rect": {"top": 0, "left": 1, "bottom": 2, "right": 3},
    "roundRect": {"top": 0, "left": 1, "bottom": 2, "right": 3},
    "ellipse": {"top": 0, "left": 2, "bottom": 4, "right": 6},
    "diamond": {"top": 0, "left": 1, "bottom": 2, "right": 3},
}

NODE_KIND_TO_PRST: dict[str, str] = {
    "box": "rect",
    "rect": "rect",
    "round_rect": "roundRect",
    "roundRect": "roundRect",
    "dashed_box": "rect",
    "zone": "rect",
    "ellipse": "ellipse",
    "circle": "ellipse",
    "diamond": "diamond",
    "triangle": "triangle",
    "textbox": "rect",
    "label": "rect",
}

CONNECTOR_STYLE_TO_PRST: dict[str, str] = {
    "straight": "straightConnector1",
    "elbow": "bentConnector3",
    "bent2": "bentConnector2",
    "bent3": "bentConnector3",
    "bent4": "bentConnector4",
    "bent5": "bentConnector5",
}

DASH_STYLES: dict[str, str] = {
    "solid": "solid",
    "dash": "dash",
    "dashed": "dash",
    "dot": "sysDot",
    "dotted": "sysDot",
    "sysDot": "sysDot",
    "dashDot": "dashDot",
    "dashdot": "dashDot",
    "lgDash": "lgDash",
    "lgDashDot": "lgDashDot",
}

ARROW_TYPES = {"none", "triangle", "stealth", "arrow", "oval", "diamond"}
ARROW_SIZES = {"sm", "med", "lg"}
ALIGN_MAP = {"left": "l", "center": "ctr", "right": "r", "justify": "just"}
VALIGN_MAP = {"top": "t", "middle": "ctr", "center": "ctr", "bottom": "b"}

# ECMA-376 strict child element orders for safe in-place XML edits
_RPR_ORDER = [
    "ln",
    "noFill",
    "solidFill",
    "gradFill",
    "blipFill",
    "pattFill",
    "grpFill",
    "effectLst",
    "effectDag",
    "highlight",
    "uLnTx",
    "uLn",
    "uFillTx",
    "uFill",
    "latin",
    "ea",
    "cs",
    "sym",
    "hlinkClick",
    "hlinkMouseOver",
    "rtl",
    "extLst",
]

_LN_ORDER = [
    "noFill",
    "solidFill",
    "gradFill",
    "pattFill",
    "prstDash",
    "custDash",
    "round",
    "bevel",
    "miter",
    "headEnd",
    "tailEnd",
    "extLst",
]

_SPPR_ORDER = [
    "xfrm",
    "custGeom",
    "prstGeom",
    "noFill",
    "solidFill",
    "gradFill",
    "blipFill",
    "pattFill",
    "grpFill",
    "ln",
    "effectLst",
    "effectDag",
    "scene3d",
    "sp3d",
    "extLst",
]

_FILL_TAGS = {"noFill", "solidFill", "gradFill", "blipFill", "pattFill", "grpFill"}
_DASH_TAGS = {"prstDash", "custDash"}


# ---------------------------------------------------------------------------
# Low-level XML & unit helpers
# ---------------------------------------------------------------------------


def qname(prefix: str, local: str) -> str:
    ns_map = {"p": NS_P, "a": NS_A, "r": NS_R, "xml": NS_XML}
    return f"{{{ns_map[prefix]}}}{local}"


def local_tag(elem: ET._Element) -> str:
    if not isinstance(elem.tag, str):
        return ""
    return ET.QName(elem.tag).localname


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_file(path: Path) -> str:
    return sha256_bytes(path.read_bytes())


def parse_xml_safe(data: bytes) -> ET._Element:
    parser = ET.XMLParser(resolve_entities=False, no_network=True, load_dtd=False)
    return ET.fromstring(data, parser)


def serialize_xml(root: ET._Element) -> bytes:
    return ET.tostring(root, encoding="UTF-8", xml_declaration=True, standalone=True)


def normalize_hex_color(value: str) -> str:
    raw = str(value).strip()
    if raw.startswith("#"):
        raw = raw[1:]
    if not re.fullmatch(r"[0-9A-Fa-f]{6}", raw):
        raise ValueError(f"Expected 6-digit hex color (e.g. '#111111'), got {value!r}")
    return raw.upper()


def unit_to_emu(value: float, unit: str) -> int:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise ValueError(f"Expected finite numeric coordinate, got {value!r}")
    u = unit.lower().strip()
    if u in {"in", "inch", "inches"}:
        emu = round(float(value) * EMU_PER_INCH)
    elif u in {"mm", "millimeter", "millimeters"}:
        emu = round(float(value) * EMU_PER_MM)
    elif u in {"pt", "point", "points"}:
        emu = round(float(value) * EMU_PER_PT)
    elif u == "emu":
        emu = round(float(value))
    else:
        raise ValueError(f"Unsupported unit {unit!r}; expected 'in', 'mm', 'pt', or 'emu'")
    if emu < MIN_COORD_EMU or emu > MAX_COORD_EMU:
        raise ValueError(
            f"Coordinate {value!r} {unit} (emu={emu}) exceeds OOXML ST_Coordinate "
            f"[{MIN_COORD_EMU}, {MAX_COORD_EMU}]"
        )
    return emu


def _font_pt_to_sz(pt: Any, label: str = "font_pt") -> int:
    if isinstance(pt, bool) or not isinstance(pt, (int, float)) or not math.isfinite(pt):
        raise ValueError(f"{label} must be a finite number, got {pt!r}")
    val = float(pt)
    if val < MIN_FONT_PT or val > MAX_FONT_PT:
        raise ValueError(
            f"{label} must be between {MIN_FONT_PT} and {MAX_FONT_PT} pt (OOXML ST_TextFontSize), got {pt!r}"
        )
    sz = round(val * 100)
    if sz < MIN_FONT_SZ or sz > MAX_FONT_SZ:
        raise ValueError(f"{label} converts to out-of-range OOXML sz={sz}")
    return sz


def _stroke_pt_to_emu(pt: Any, label: str = "stroke_pt") -> int:
    if isinstance(pt, bool) or not isinstance(pt, (int, float)) or not math.isfinite(pt):
        raise ValueError(f"{label} must be a finite number, got {pt!r}")
    val = float(pt)
    if val <= 0.0 or val > MAX_STROKE_PT:
        raise ValueError(
            f"{label} must be > 0 and <= {MAX_STROKE_PT} pt (OOXML ST_LineWidth), got {pt!r}"
        )
    if val < MIN_STROKE_PT:
        raise ValueError(f"{label} must be >= {MIN_STROKE_PT} pt, got {pt!r}")
    return round(val * EMU_PER_PT)


def _rotation_deg_to_ooxml(deg: Any, label: str = "rotation_deg") -> tuple[float, int | None]:
    if isinstance(deg, bool) or not isinstance(deg, (int, float)) or not math.isfinite(deg):
        raise ValueError(f"{label} must be a finite number, got {deg!r}")
    val = float(deg)
    if abs(val) > 36000.0:
        raise ValueError(f"{label} out of safe range: {deg!r}")
    norm = val % 360.0
    if abs(norm) <= 1e-6 or abs(norm - 360.0) <= 1e-6:
        return 0.0, None
    return val, round(norm * 60000)


def has_cjk(text: str) -> bool:
    for ch in text:
        cp = ord(ch)
        if (
            0x2E80 <= cp <= 0xA4CF
            or 0xAC00 <= cp <= 0xD7AF
            or 0xF900 <= cp <= 0xFAFF
            or 0xFE30 <= cp <= 0xFE4F
            or 0xFF00 <= cp <= 0xFFEF
        ):
            return True
    return False


def _insert_ordered(parent: ET._Element, new_child: ET._Element, order: list[str]) -> None:
    """Insert ``new_child`` into ``parent`` obeying ECMA-376 child sequence."""
    new_name = local_tag(new_child)
    if new_name not in order:
        parent.append(new_child)
        return
    new_rank = order.index(new_name)
    for idx, existing in enumerate(parent):
        ename = local_tag(existing)
        if ename in order and order.index(ename) > new_rank:
            parent.insert(idx, new_child)
            return
    parent.append(new_child)


def _replace_or_insert(
    parent: ET._Element,
    new_child: ET._Element,
    replace_locals: set[str],
    order: list[str],
) -> None:
    for existing in list(parent):
        if local_tag(existing) in replace_locals:
            parent.remove(existing)
    _insert_ordered(parent, new_child, order)


def _make_solid_fill(hex_color: str, alpha_pct: float | None = None) -> ET._Element:
    fill = ET.Element(qname("a", "solidFill"))
    clr = ET.SubElement(fill, qname("a", "srgbClr"), val=normalize_hex_color(hex_color))
    if alpha_pct is not None:
        if isinstance(alpha_pct, bool) or not (0.0 <= float(alpha_pct) <= 100.0):
            raise ValueError(f"alpha_pct must be between 0 and 100, got {alpha_pct!r}")
        alpha_val = round(float(alpha_pct) * 1000)
        if alpha_val < 100000:
            ET.SubElement(clr, qname("a", "alpha"), val=str(alpha_val))
    return fill


def _make_arrow_end(tag_local: str, spec: dict[str, Any] | str) -> ET._Element:
    if isinstance(spec, str):
        atype, w, length = spec, None, None
    elif isinstance(spec, dict):
        atype = str(spec.get("type", "triangle"))
        w = spec.get("w")
        length = spec.get("len")
    else:
        raise ValueError(f"Invalid arrow spec: {spec!r}")
    if atype not in ARROW_TYPES:
        raise ValueError(f"Unsupported arrow type {atype!r}; allowed: {sorted(ARROW_TYPES)}")
    attrs = {"type": atype}
    if atype != "none":
        if w is not None:
            if w not in ARROW_SIZES:
                raise ValueError(f"Unsupported arrow width {w!r}; allowed: {sorted(ARROW_SIZES)}")
            attrs["w"] = w
        if length is not None:
            if length not in ARROW_SIZES:
                raise ValueError(f"Unsupported arrow len {length!r}; allowed: {sorted(ARROW_SIZES)}")
            attrs["len"] = length
    return ET.Element(qname("a", tag_local), **attrs)


def _ordered_slide_parts(parts: dict[str, bytes]) -> list[str]:
    if "ppt/presentation.xml" not in parts or "ppt/_rels/presentation.xml.rels" not in parts:
        raise ValueError("Invalid PPTX: missing presentation.xml or presentation.xml.rels")
    pres = parse_xml_safe(parts["ppt/presentation.xml"])
    rels = parse_xml_safe(parts["ppt/_rels/presentation.xml.rels"])
    rel_map: dict[str, str] = {}
    for rel in rels.findall(f"{{{NS_PKG_REL}}}Relationship"):
        rid = rel.get("Id")
        target = rel.get("Target")
        if rid and target:
            norm = target.lstrip("/")
            if not norm.startswith("ppt/"):
                norm = "ppt/" + norm.lstrip("./")
            rel_map[rid] = norm
    ordered: list[str] = []
    for sld_id in pres.findall("p:sldIdLst/p:sldId", NS):
        rid = sld_id.get(qname("r", "id"))
        if not rid or rid not in rel_map:
            raise ValueError(f"Presentation slide relationship {rid!r} not found")
        ordered.append(rel_map[rid])
    return ordered


def _load_pptx_parts(path: Path) -> dict[str, bytes]:
    with zipfile.ZipFile(path, "r") as zf:
        names = zf.namelist()
        if len(names) != len(set(names)):
            raise ValueError(f"Duplicate ZIP entries in {path}")
        return {name: zf.read(name) for name in names}


def _write_pptx_parts(parts: dict[str, bytes], destination: Path, overwrite: bool = False) -> None:
    destination.parent.mkdir(parents=True, exist_ok=True)
    if destination.exists() and not overwrite:
        raise FileExistsError(f"Output already exists (use --overwrite to replace): {destination}")
    fd_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            prefix=f".{destination.stem}-",
            suffix=".pptx",
            dir=destination.parent,
            delete=False,
        ) as tmp:
            fd_path = Path(tmp.name)
        with zipfile.ZipFile(fd_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            for name, payload in parts.items():
                zf.writestr(name, payload)
        fd_path.replace(destination)
        fd_path = None
    finally:
        if fd_path is not None and fd_path.exists():
            fd_path.unlink()


def _extract_xfrm_geometry(node: ET._Element) -> dict[str, Any] | None:
    if local_tag(node) == "grpSp":
        xfrm = node.find("p:grpSpPr/a:xfrm", NS)
    else:
        xfrm = node.find("p:spPr/a:xfrm", NS)
    if xfrm is None:
        return None
    off = xfrm.find("a:off", NS)
    ext = xfrm.find("a:ext", NS)
    if off is None or ext is None:
        return None
    geom: dict[str, Any] = {
        "x": int(off.get("x", "0")),
        "y": int(off.get("y", "0")),
        "cx": int(ext.get("cx", "0")),
        "cy": int(ext.get("cy", "0")),
        "rot": int(xfrm.get("rot", "0")),
        "flipH": xfrm.get("flipH", "0") in ("1", "true"),
        "flipV": xfrm.get("flipV", "0") in ("1", "true"),
    }
    if local_tag(node) == "grpSp":
        ch_off = xfrm.find("a:chOff", NS)
        ch_ext = xfrm.find("a:chExt", NS)
        if ch_off is not None and ch_ext is not None:
            geom["chX"] = int(ch_off.get("x", "0"))
            geom["chY"] = int(ch_off.get("y", "0"))
            geom["chCx"] = int(ch_ext.get("cx", "0"))
            geom["chCy"] = int(ch_ext.get("cy", "0"))
    return geom


def _node_cnvpr(node: ET._Element) -> ET._Element | None:
    tag = local_tag(node)
    if tag == "sp":
        return node.find("p:nvSpPr/p:cNvPr", NS)
    if tag == "cxnSp":
        return node.find("p:nvCxnSpPr/p:cNvPr", NS)
    if tag == "pic":
        return node.find("p:nvPicPr/p:cNvPr", NS)
    if tag == "grpSp":
        return node.find("p:nvGrpSpPr/p:cNvPr", NS)
    if tag == "graphicFrame":
        return node.find("p:nvGraphicFramePr/p:cNvPr", NS)
    return None


def _is_textbox_sp(node: ET._Element) -> bool:
    if local_tag(node) != "sp":
        return False
    cnv_sp = node.find("p:nvSpPr/p:cNvSpPr", NS)
    return cnv_sp is not None and cnv_sp.get("txBox", "0") in ("1", "true")


def _iter_slide_objects(sp_tree: ET._Element, parent_group: str | None = None):
    for child in sp_tree:
        tag = local_tag(child)
        if tag in {"sp", "cxnSp", "pic", "graphicFrame"}:
            yield child, parent_group
        elif tag == "grpSp":
            cnv = _node_cnvpr(child)
            gname = cnv.get("name", "") if cnv is not None else ""
            yield child, parent_group
            yield from _iter_slide_objects(child, parent_group=gname or parent_group)


_COLOR_TAGS = {"srgbClr", "schemeClr", "prstClr", "scrgbClr", "hslClr", "sysClr"}


def _color_elem_is_zero_alpha(color_elem: ET._Element) -> bool:
    alpha = color_elem.find("a:alpha", NS)
    if alpha is None:
        return False
    raw = (alpha.get("val") or "").strip()
    if raw.endswith("%"):
        try:
            return float(raw[:-1]) <= 0.0
        except ValueError:
            return False
    try:
        return int(raw) <= 0
    except ValueError:
        return False


def _fill_element_is_visible(elem: ET._Element) -> bool:
    tag = local_tag(elem)
    if tag == "noFill":
        return False
    if tag == "gradFill":
        stops = elem.findall("a:gsLst/a:gs", NS)
        if not stops:
            return True
        for stop in stops:
            colors = [c for c in stop if local_tag(c) in _COLOR_TAGS]
            if not colors:
                return True
            if any(not _color_elem_is_zero_alpha(c) for c in colors):
                return True
        return False
    colors = [c for c in elem if local_tag(c) in _COLOR_TAGS]
    if not colors:
        return True
    return any(not _color_elem_is_zero_alpha(c) for c in colors)


def _shape_has_visible_fill(sp: ET._Element) -> bool:
    sp_pr = sp.find("p:spPr", NS)
    if sp_pr is None:
        return False
    if sp_pr.find("a:noFill", NS) is not None:
        return False
    for tag in ("solidFill", "gradFill", "blipFill", "pattFill", "grpFill"):
        elem = sp_pr.find(f"a:{tag}", NS)
        if elem is not None:
            return _fill_element_is_visible(elem)
    # Check style reference fillRef idx > 0
    fill_ref = sp.find("p:style/a:fillRef", NS)
    if fill_ref is not None and fill_ref.get("idx", "0") != "0":
        return True
    return False


def _shape_has_visible_stroke(node: ET._Element) -> bool:
    sp_pr = node.find("p:spPr", NS)
    if sp_pr is None:
        return False
    ln = sp_pr.find("a:ln", NS)
    if ln is not None:
        if ln.find("a:noFill", NS) is not None:
            return False
        if ln.get("w") == "0":
            return False
        for tag in ("solidFill", "gradFill", "pattFill"):
            elem = ln.find(f"a:{tag}", NS)
            if elem is not None:
                return _fill_element_is_visible(elem)
        return False
    # Check style reference lnRef idx > 0
    ln_ref = node.find("p:style/a:lnRef", NS)
    if ln_ref is not None and ln_ref.get("idx", "0") != "0":
        return True
    return False


def _inherited_rpr_sources(tx_body: ET._Element, para: ET._Element) -> list[ET._Element]:
    """Return paragraph ``defRPr`` and shape ``lstStyle`` level ``defRPr`` in precedence order."""
    sources: list[ET._Element] = []
    p_pr = para.find("a:pPr", NS)
    lvl = 0
    if p_pr is not None:
        def_rpr = p_pr.find("a:defRPr", NS)
        if def_rpr is not None:
            sources.append(def_rpr)
        lvl_raw = p_pr.get("lvl")
        if lvl_raw is not None and lvl_raw.isdigit():
            lvl = max(0, min(8, int(lvl_raw)))
    lst_style = tx_body.find("a:lstStyle", NS)
    if lst_style is not None:
        lvl_ppr = lst_style.find(f"a:lvl{lvl + 1}pPr", NS)
        if lvl_ppr is not None:
            lst_def = lvl_ppr.find("a:defRPr", NS)
            if lst_def is not None:
                sources.append(lst_def)
        else:
            def_ppr = lst_style.find("a:defPPr", NS)
            if def_ppr is not None:
                lst_def = def_ppr.find("a:defRPr", NS)
                if lst_def is not None:
                    sources.append(lst_def)
    return sources


def _anchor_point_emu(bounds: tuple[int, int, int, int], side: str) -> tuple[int, int]:
    x, y, cx, cy = bounds
    if side == "top":
        return (x + cx // 2, y)
    if side == "left":
        return (x, y + cy // 2)
    if side == "bottom":
        return (x + cx // 2, y + cy)
    if side == "right":
        return (x + cx, y + cy // 2)
    raise ValueError(f"Unsupported connector anchor side {side!r}; expected top/left/bottom/right")


# ---------------------------------------------------------------------------
# Subcommand 1: build
# ---------------------------------------------------------------------------


def _resolve_canvas_emu(canvas: dict[str, Any]) -> tuple[int, int, float, float]:
    """Return ``(slide_w_emu, slide_h_emu, pub_width_mm, font_scale)``."""
    preset = str(canvas.get("preset", "ieee-single")).strip()
    if preset in IEEE_PRESETS_IN:
        default_w_in, default_h_in = IEEE_PRESETS_IN[preset]
    elif preset == "custom":
        default_w_in, default_h_in = 3.5, 2.2
    else:
        raise ValueError(
            f"Unsupported canvas preset {preset!r}; expected 'ieee-single', 'ieee-double', or 'custom'"
        )

    if "width_in" in canvas and "width_mm" in canvas:
        raise ValueError("Specify only one of canvas.width_in or canvas.width_mm")
    if "height_in" in canvas and "height_mm" in canvas:
        raise ValueError("Specify only one of canvas.height_in or canvas.height_mm")

    if "width_mm" in canvas:
        w_emu = unit_to_emu(canvas["width_mm"], "mm")
    elif "width_in" in canvas:
        w_emu = unit_to_emu(canvas["width_in"], "in")
    else:
        w_emu = unit_to_emu(default_w_in, "in")

    if "height_mm" in canvas:
        h_emu = unit_to_emu(canvas["height_mm"], "mm")
    elif "height_in" in canvas:
        h_emu = unit_to_emu(canvas["height_in"], "in")
    else:
        h_emu = unit_to_emu(default_h_in, "in")

    if w_emu < MIN_SLIDE_EMU or h_emu < MIN_SLIDE_EMU or w_emu > MAX_SLIDE_EMU or h_emu > MAX_SLIDE_EMU:
        raise ValueError(
            f"Slide dimensions must be between 1.0 in and 56.0 in; got "
            f"{w_emu / EMU_PER_INCH:.3f} x {h_emu / EMU_PER_INCH:.3f} in"
        )

    slide_w_mm = w_emu / EMU_PER_MM
    pub_raw = canvas.get("publication_width_mm", slide_w_mm)
    if isinstance(pub_raw, bool) or not isinstance(pub_raw, (int, float)) or not math.isfinite(pub_raw):
        raise ValueError(f"publication_width_mm must be a finite number, got {pub_raw!r}")
    pub_w_mm = float(pub_raw)
    if pub_w_mm <= 0:
        raise ValueError(f"publication_width_mm must be positive, got {pub_w_mm!r}")
    font_scale = slide_w_mm / pub_w_mm
    return w_emu, h_emu, pub_w_mm, font_scale


def _build_txbody(
    node_spec: dict[str, Any],
    *,
    default_font: str,
    default_ea_font: str | None,
    default_font_pt: float,
    default_color: str,
    font_scale: float,
    is_textbox: bool,
) -> ET._Element:
    tx_body = ET.Element(qname("p", "txBody"))
    valign_raw = str(node_spec.get("valign", "top" if is_textbox else "middle")).lower()
    if valign_raw not in VALIGN_MAP:
        raise ValueError(f"Unsupported valign {valign_raw!r}")
    pad_default = 0.0 if is_textbox else 0.04
    pad_x = unit_to_emu(float(node_spec.get("pad_x_in", pad_default)), "in")
    pad_y = unit_to_emu(float(node_spec.get("pad_y_in", pad_default / 2.0)), "in")
    wrap_val = "none" if node_spec.get("wrap") is False else "square"
    body_pr = ET.SubElement(
        tx_body,
        qname("a", "bodyPr"),
        wrap=wrap_val,
        lIns=str(pad_x),
        tIns=str(pad_y),
        rIns=str(pad_x),
        bIns=str(pad_y),
        anchor=VALIGN_MAP[valign_raw],
    )
    if node_spec.get("upright_text"):
        body_pr.set("upright", "1")
    ET.SubElement(body_pr, qname("a", "noAutofit"))
    ET.SubElement(tx_body, qname("a", "lstStyle"))

    default_align = str(node_spec.get("align", "left" if is_textbox else "center")).lower()
    if default_align not in ALIGN_MAP:
        raise ValueError(f"Unsupported align {default_align!r}")

    node_font = str(node_spec.get("font_family") or default_font)
    node_ea_font = node_spec.get("east_asian_font", default_ea_font)
    node_color = str(node_spec.get("text_color") or default_color)
    node_bold = bool(node_spec.get("bold", False))
    node_italic = bool(node_spec.get("italic", False))
    node_font_pt_raw = node_spec.get("font_pt", default_font_pt)
    node_end_sz = _font_pt_to_sz(
        float(node_font_pt_raw) * font_scale
        if not isinstance(node_font_pt_raw, bool) and isinstance(node_font_pt_raw, (int, float))
        else node_font_pt_raw,
        label="node font_pt",
    )
    node_font_pt = float(node_font_pt_raw)

    paragraphs_spec = node_spec.get("paragraphs")
    if paragraphs_spec is None:
        if "runs" in node_spec:
            paragraphs_spec = [{"align": default_align, "runs": node_spec["runs"]}]
        elif node_spec.get("text") is not None:
            lines = str(node_spec["text"]).split("\n")
            paragraphs_spec = [
                {"align": default_align, "runs": [{"text": line}]} for line in lines
            ]
        else:
            paragraphs_spec = []

    if not paragraphs_spec:
        ET.SubElement(tx_body, qname("a", "p"))
        return tx_body

    for p_item in paragraphs_spec:
        if isinstance(p_item, str):
            p_align = default_align
            runs_list: list[Any] = [{"text": p_item}]
            space_after_pt = None
        elif isinstance(p_item, dict):
            p_align = str(p_item.get("align", default_align)).lower()
            if p_align not in ALIGN_MAP:
                raise ValueError(f"Unsupported paragraph align {p_align!r}")
            runs_list = p_item.get("runs") or (
                [{"text": str(p_item["text"])}] if "text" in p_item else []
            )
            space_after_pt = p_item.get("space_after_pt")
        else:
            raise ValueError(f"Invalid paragraph spec: {p_item!r}")

        p_elem = ET.SubElement(tx_body, qname("a", "p"))
        p_pr = ET.SubElement(p_elem, qname("a", "pPr"), algn=ALIGN_MAP[p_align])
        if space_after_pt is not None:
            if (
                isinstance(space_after_pt, bool)
                or not isinstance(space_after_pt, (int, float))
                or not math.isfinite(space_after_pt)
                or float(space_after_pt) < 0.0
                or float(space_after_pt) * font_scale > 1584.0
            ):
                raise ValueError(f"Invalid space_after_pt: {space_after_pt!r}")
            spc_aft = ET.SubElement(p_pr, qname("a", "spcAft"))
            ET.SubElement(spc_aft, qname("a", "spcPts"), val=str(round(float(space_after_pt) * font_scale * 100)))

        for r_item in runs_list:
            if isinstance(r_item, str):
                r_item = {"text": r_item}
            r_text = str(r_item.get("text", ""))
            r_elem = ET.SubElement(p_elem, qname("a", "r"))
            r_pt_raw = r_item.get("font_pt", node_font_pt)
            sz = _font_pt_to_sz(
                float(r_pt_raw) * font_scale
                if not isinstance(r_pt_raw, bool) and isinstance(r_pt_raw, (int, float))
                else r_pt_raw,
                label="run font_pt",
            )
            r_pr = ET.SubElement(r_elem, qname("a", "rPr"), lang="en-US", sz=str(sz), dirty="0")
            if bool(r_item.get("bold", node_bold)):
                r_pr.set("b", "1")
            if bool(r_item.get("italic", node_italic)):
                r_pr.set("i", "1")
            if bool(r_item.get("underline", False)):
                r_pr.set("u", "sng")
            if r_item.get("subscript"):
                r_pr.set("baseline", str(int(r_item.get("baseline", -25000))))
            elif r_item.get("superscript"):
                r_pr.set("baseline", str(int(r_item.get("baseline", 30000))))
            elif r_item.get("baseline") is not None:
                r_pr.set("baseline", str(int(r_item["baseline"])))

            r_color = str(r_item.get("color") or node_color)
            r_pr.append(_make_solid_fill(r_color))

            r_font = str(r_item.get("font_family") or node_font)
            ET.SubElement(r_pr, qname("a", "latin"), typeface=r_font)
            r_ea = r_item.get("east_asian_font", node_ea_font)
            if r_ea:
                ET.SubElement(r_pr, qname("a", "ea"), typeface=str(r_ea))
            elif has_cjk(r_text):
                ET.SubElement(r_pr, qname("a", "ea"), typeface="SimSun")
            ET.SubElement(r_pr, qname("a", "cs"), typeface=r_font)

            t_elem = ET.SubElement(r_elem, qname("a", "t"))
            if r_text and (r_text[0].isspace() or r_text[-1].isspace()):
                t_elem.set(qname("xml", "space"), "preserve")
            t_elem.text = r_text

        ET.SubElement(p_elem, qname("a", "endParaRPr"), lang="en-US", sz=str(node_end_sz))

    return tx_body


def _build_shape_sp(
    node_spec: dict[str, Any],
    *,
    shape_id: int,
    unit: str,
    default_font: str,
    default_ea_font: str | None,
    default_font_pt: float,
    default_stroke_pt: float,
    default_color: str,
    font_scale: float,
) -> tuple[ET._Element, dict[str, Any]]:
    name = str(node_spec["id"]).strip()
    if not name:
        raise ValueError("Each node must have a non-empty 'id'")
    kind = str(node_spec.get("kind", "box")).strip()
    if kind not in NODE_KIND_TO_PRST:
        raise ValueError(f"Unsupported node kind {kind!r} on {name!r}")
    prst = NODE_KIND_TO_PRST[kind]
    is_textbox = kind in {"textbox", "label"}
    is_zone = kind in {"dashed_box", "zone"}

    x_emu = unit_to_emu(node_spec["x"], unit)
    y_emu = unit_to_emu(node_spec["y"], unit)
    w_emu = unit_to_emu(node_spec["w"], unit)
    h_emu = unit_to_emu(node_spec["h"], unit)
    if w_emu <= 0 or h_emu <= 0:
        raise ValueError(f"Node {name!r} must have positive width and height")

    rot_deg, rot_ooxml = _rotation_deg_to_ooxml(node_spec.get("rotation_deg", 0.0), label=f"rotation_deg on {name!r}")

    sp = ET.Element(qname("p", "sp"))
    nv_sp_pr = ET.SubElement(sp, qname("p", "nvSpPr"))
    ET.SubElement(nv_sp_pr, qname("p", "cNvPr"), id=str(shape_id), name=name)
    cnv_sp_pr = ET.SubElement(nv_sp_pr, qname("p", "cNvSpPr"))
    if is_textbox:
        cnv_sp_pr.set("txBox", "1")
    ET.SubElement(nv_sp_pr, qname("p", "nvPr"))

    sp_pr = ET.SubElement(sp, qname("p", "spPr"))
    xfrm = ET.SubElement(sp_pr, qname("a", "xfrm"))
    if rot_ooxml is not None:
        xfrm.set("rot", str(rot_ooxml))
    ET.SubElement(xfrm, qname("a", "off"), x=str(x_emu), y=str(y_emu))
    ET.SubElement(xfrm, qname("a", "ext"), cx=str(w_emu), cy=str(h_emu))

    prst_geom = ET.SubElement(sp_pr, qname("a", "prstGeom"), prst=prst)
    av_lst = ET.SubElement(prst_geom, qname("a", "avLst"))
    if prst == "roundRect" and "corner_radius" in node_spec:
        adj_val = max(0, min(50000, round(float(node_spec["corner_radius"]) * 100000)))
        ET.SubElement(av_lst, qname("a", "gd"), name="adj", fmla=f"val {adj_val}")

    # Fill
    fill_raw = node_spec.get("fill")
    if fill_raw is None:
        fill_raw = "none" if (is_textbox or is_zone) else "#FFFFFF"
    if str(fill_raw).lower() == "none":
        ET.SubElement(sp_pr, qname("a", "noFill"))
    else:
        sp_pr.append(_make_solid_fill(str(fill_raw), node_spec.get("fill_alpha_pct")))

    # Stroke
    stroke_raw = node_spec.get("stroke")
    if stroke_raw is None:
        stroke_raw = "none" if is_textbox else default_color
    ln = ET.SubElement(sp_pr, qname("a", "ln"))
    if str(stroke_raw).lower() == "none":
        ET.SubElement(ln, qname("a", "noFill"))
    else:
        stroke_pt_raw = node_spec.get("stroke_pt", default_stroke_pt)
        stroke_emu = _stroke_pt_to_emu(
            float(stroke_pt_raw) * font_scale
            if not isinstance(stroke_pt_raw, bool) and isinstance(stroke_pt_raw, (int, float))
            else stroke_pt_raw,
            label=f"stroke_pt on {name!r}",
        )
        ln.set("w", str(stroke_emu))
        ln.append(_make_solid_fill(str(stroke_raw)))
        dash_raw = node_spec.get("dash")
        if dash_raw is None and is_zone:
            dash_raw = "dash"
        if dash_raw is not None:
            dash_key = str(dash_raw)
            if dash_key not in DASH_STYLES:
                raise ValueError(f"Unsupported dash style {dash_key!r} on {name!r}")
            ET.SubElement(ln, qname("a", "prstDash"), val=DASH_STYLES[dash_key])

    tx_body = _build_txbody(
        node_spec,
        default_font=default_font,
        default_ea_font=default_ea_font,
        default_font_pt=default_font_pt,
        default_color=default_color,
        font_scale=font_scale,
        is_textbox=is_textbox,
    )
    sp.append(tx_body)

    meta = {
        "id": shape_id,
        "name": name,
        "kind": kind,
        "prst": prst,
        "bounds": (x_emu, y_emu, w_emu, h_emu),
        "rotation_deg": rot_deg,
        "glue_supported": prst in GLUE_PRESET_SITES and abs(rot_deg) <= 1e-6 and not is_textbox,
    }
    return sp, meta


def _build_connector_cxnsp(
    conn_spec: dict[str, Any],
    *,
    shape_id: int,
    node_registry: dict[str, dict[str, Any]],
    default_stroke_pt: float,
    default_color: str,
    font_scale: float,
) -> ET._Element:
    name = str(conn_spec.get("id") or f"conn_{shape_id}").strip()
    src_name = str(conn_spec["from"]).strip()
    dst_name = str(conn_spec["to"]).strip()
    if src_name not in node_registry:
        raise ValueError(f"Connector {name!r}: unknown source node {src_name!r}")
    if dst_name not in node_registry:
        raise ValueError(f"Connector {name!r}: unknown target node {dst_name!r}")

    src = node_registry[src_name]
    dst = node_registry[dst_name]
    for role, node in (("from", src), ("to", dst)):
        if not node.get("glue_supported"):
            raise ValueError(
                f"Connector {name!r}: {role} node {node['name']!r} (kind={node['kind']!r}, "
                f"prst={node.get('prst')!r}, rot={node.get('rotation_deg', 0)}) is not a "
                f"verified glue-supported top-level shape (allowed unrotated presets: "
                f"{sorted(GLUE_PRESET_SITES)})"
            )

    from_side = str(conn_spec.get("from_side", "right")).lower().strip()
    to_side = str(conn_spec.get("to_side", "left")).lower().strip()
    src_sites = GLUE_PRESET_SITES[src["prst"]]
    dst_sites = GLUE_PRESET_SITES[dst["prst"]]
    if from_side not in src_sites:
        raise ValueError(f"Connector {name!r}: invalid from_side {from_side!r}")
    if to_side not in dst_sites:
        raise ValueError(f"Connector {name!r}: invalid to_side {to_side!r}")

    x1, y1 = _anchor_point_emu(src["bounds"], from_side)
    x2, y2 = _anchor_point_emu(dst["bounds"], to_side)
    off_x, off_y = min(x1, x2), min(y1, y2)
    cx, cy = abs(x2 - x1), abs(y2 - y1)

    style = str(conn_spec.get("style", "straight")).lower().strip()
    if style not in CONNECTOR_STYLE_TO_PRST:
        raise ValueError(
            f"Connector {name!r}: unsupported style {style!r}; expected {sorted(CONNECTOR_STYLE_TO_PRST)}"
        )
    prst = CONNECTOR_STYLE_TO_PRST[style]

    cxn = ET.Element(qname("p", "cxnSp"))
    nv = ET.SubElement(cxn, qname("p", "nvCxnSpPr"))
    ET.SubElement(nv, qname("p", "cNvPr"), id=str(shape_id), name=name)
    cnv_cxn = ET.SubElement(nv, qname("p", "cNvCxnSpPr"))
    ET.SubElement(cnv_cxn, qname("a", "stCxn"), id=str(src["id"]), idx=str(src_sites[from_side]))
    ET.SubElement(cnv_cxn, qname("a", "endCxn"), id=str(dst["id"]), idx=str(dst_sites[to_side]))
    ET.SubElement(nv, qname("p", "nvPr"))

    sp_pr = ET.SubElement(cxn, qname("p", "spPr"))
    xfrm = ET.SubElement(sp_pr, qname("a", "xfrm"))
    if x2 < x1:
        xfrm.set("flipH", "1")
    if y2 < y1:
        xfrm.set("flipV", "1")
    ET.SubElement(xfrm, qname("a", "off"), x=str(off_x), y=str(off_y))
    ET.SubElement(xfrm, qname("a", "ext"), cx=str(cx), cy=str(cy))

    prst_geom = ET.SubElement(sp_pr, qname("a", "prstGeom"), prst=prst)
    ET.SubElement(prst_geom, qname("a", "avLst"))

    stroke_pt_raw = conn_spec.get("stroke_pt", default_stroke_pt)
    stroke_emu = _stroke_pt_to_emu(
        float(stroke_pt_raw) * font_scale
        if not isinstance(stroke_pt_raw, bool) and isinstance(stroke_pt_raw, (int, float))
        else stroke_pt_raw,
        label=f"Connector {name!r} stroke_pt",
    )
    ln = ET.SubElement(sp_pr, qname("a", "ln"), w=str(stroke_emu))
    ln.append(_make_solid_fill(str(conn_spec.get("color") or default_color)))

    dash_raw = conn_spec.get("dash")
    if dash_raw is not None:
        dash_key = str(dash_raw)
        if dash_key not in DASH_STYLES:
            raise ValueError(f"Connector {name!r}: unsupported dash style {dash_key!r}")
        ET.SubElement(ln, qname("a", "prstDash"), val=DASH_STYLES[dash_key])

    head_spec = conn_spec.get("head_arrow")
    tail_spec = conn_spec.get("tail_arrow", {"type": "triangle", "w": "sm", "len": "sm"})
    if head_spec is not None:
        ln.append(_make_arrow_end("headEnd", head_spec))
    if tail_spec is not None:
        ln.append(_make_arrow_end("tailEnd", tail_spec))

    return cxn


def _set_slide_background(slide_root: ET._Element, hex_color: str) -> None:
    c_sld = slide_root.find("p:cSld", NS)
    if c_sld is None:
        raise ValueError("Slide XML missing p:cSld")
    existing = c_sld.find("p:bg", NS)
    if existing is not None:
        c_sld.remove(existing)
    bg = ET.Element(qname("p", "bg"))
    bg_pr = ET.SubElement(bg, qname("p", "bgPr"))
    bg_pr.append(_make_solid_fill(hex_color))
    ET.SubElement(bg_pr, qname("a", "effectLst"))
    c_sld.insert(0, bg)


def build_schematic(
    spec: dict[str, Any],
    output_pptx: Path,
    *,
    base_dir: Path | None = None,
    overwrite: bool = False,
) -> dict[str, Any]:
    if output_pptx.exists() and not overwrite:
        raise FileExistsError(f"Output already exists (use --overwrite to replace): {output_pptx}")

    canvas = spec.get("canvas") or {}
    w_emu, h_emu, pub_w_mm, font_scale = _resolve_canvas_emu(canvas)
    unit = str(canvas.get("units", "in")).strip().lower()
    default_font = str(canvas.get("default_font", "Times New Roman"))
    default_ea_font = canvas.get("default_east_asian_font")
    default_font_pt_raw = canvas.get("default_font_pt", 8.5)
    _font_pt_to_sz(
        float(default_font_pt_raw) * font_scale
        if not isinstance(default_font_pt_raw, bool) and isinstance(default_font_pt_raw, (int, float))
        else default_font_pt_raw,
        label="canvas.default_font_pt",
    )
    default_font_pt = float(default_font_pt_raw)
    default_stroke_pt_raw = canvas.get("default_stroke_pt", 0.75)
    _stroke_pt_to_emu(
        float(default_stroke_pt_raw) * font_scale
        if not isinstance(default_stroke_pt_raw, bool) and isinstance(default_stroke_pt_raw, (int, float))
        else default_stroke_pt_raw,
        label="canvas.default_stroke_pt",
    )
    default_stroke_pt = float(default_stroke_pt_raw)
    default_color = str(canvas.get("default_color", "#111111"))
    background = str(canvas.get("background", "#FFFFFF"))

    prs = Presentation()
    prs.slide_width = Emu(w_emu)
    prs.slide_height = Emu(h_emu)
    blank_layout = prs.slide_layouts[6]
    slide = prs.slides.add_slide(blank_layout)

    # Track unique numeric shape IDs starting above any layout/spTree reserved IDs
    sp_tree = slide.shapes._spTree
    used_ids = {
        int(elem.get("id"))
        for elem in sp_tree.xpath(".//*[@id]")
        if (elem.get("id") or "").isdigit()
    }
    next_id = max(used_ids, default=1) + 1

    def alloc_id() -> int:
        nonlocal next_id
        while next_id in used_ids:
            next_id += 1
        val = next_id
        used_ids.add(val)
        next_id += 1
        return val

    node_registry: dict[str, dict[str, Any]] = {}
    used_names: set[str] = set()
    image_count = 0
    shape_count = 0

    for node_spec in spec.get("nodes") or []:
        name = str(node_spec["id"]).strip()
        if not name:
            raise ValueError("Every node must have a non-empty 'id'")
        if name in used_names:
            raise ValueError(f"Duplicate node id: {name!r}")
        used_names.add(name)

        kind = str(node_spec.get("kind", "box")).strip()
        if kind == "image":
            img_path = Path(str(node_spec["path"]))
            if not img_path.is_absolute() and base_dir is not None:
                img_path = (base_dir / img_path).resolve()
            if not img_path.is_file():
                raise FileNotFoundError(f"Image node {name!r}: file not found: {img_path}")
            x_emu = unit_to_emu(node_spec["x"], unit)
            y_emu = unit_to_emu(node_spec["y"], unit)
            w_val = unit_to_emu(node_spec["w"], unit) if "w" in node_spec else None
            h_val = unit_to_emu(node_spec["h"], unit) if "h" in node_spec else None
            pic = slide.shapes.add_picture(
                str(img_path),
                Emu(x_emu),
                Emu(y_emu),
                width=Emu(w_val) if w_val is not None else None,
                height=Emu(h_val) if h_val is not None else None,
            )
            pic.name = name
            pic_id = pic.shape_id
            used_ids.add(pic_id)
            node_registry[name] = {
                "id": pic_id,
                "name": name,
                "kind": "image",
                "prst": None,
                "bounds": (int(pic.left), int(pic.top), int(pic.width), int(pic.height)),
                "rotation_deg": 0.0,
                "glue_supported": False,
            }
            image_count += 1
            continue

        sid = alloc_id()
        sp_elem, meta = _build_shape_sp(
            node_spec,
            shape_id=sid,
            unit=unit,
            default_font=default_font,
            default_ea_font=default_ea_font,
            default_font_pt=default_font_pt,
            default_stroke_pt=default_stroke_pt,
            default_color=default_color,
            font_scale=font_scale,
        )
        # Insert before p:extLst if present, else append
        ext_lst = sp_tree.find("p:extLst", NS)
        if ext_lst is not None:
            ext_lst.addprevious(sp_elem)
        else:
            sp_tree.append(sp_elem)
        node_registry[name] = meta
        shape_count += 1

    connector_count = 0
    for conn_spec in spec.get("connectors") or []:
        cid = alloc_id()
        cname = str(conn_spec.get("id") or f"conn_{cid}").strip()
        if cname in used_names:
            raise ValueError(f"Duplicate object id: {cname!r}")
        used_names.add(cname)
        conn_with_name = dict(conn_spec, id=cname)
        cxn_elem = _build_connector_cxnsp(
            conn_with_name,
            shape_id=cid,
            node_registry=node_registry,
            default_stroke_pt=default_stroke_pt,
            default_color=default_color,
            font_scale=font_scale,
        )
        ext_lst = sp_tree.find("p:extLst", NS)
        if ext_lst is not None:
            ext_lst.addprevious(cxn_elem)
        else:
            sp_tree.append(cxn_elem)
        connector_count += 1

    if background.lower() != "none":
        _set_slide_background(slide._element, background)

    if spec.get("notes"):
        slide.notes_slide.notes_text_frame.text = str(spec["notes"])

    buf = BytesIO()
    prs.save(buf)
    raw_bytes = buf.getvalue()

    output_pptx.parent.mkdir(parents=True, exist_ok=True)
    tmp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            prefix=f".{output_pptx.stem}-",
            suffix=".pptx",
            dir=output_pptx.parent,
            delete=False,
        ) as tmp:
            tmp_path = Path(tmp.name)
            tmp.write(raw_bytes)
        tmp_path.replace(output_pptx)
        tmp_path = None
    finally:
        if tmp_path is not None and tmp_path.exists():
            tmp_path.unlink()

    inspection = inspect_pptx(output_pptx, pub_width_mm=pub_w_mm)
    return {
        "ok": inspection["passed"],
        "output_pptx": str(output_pptx.resolve()),
        "sha256": sha256_file(output_pptx),
        "slide_size_in": [round(w_emu / EMU_PER_INCH, 4), round(h_emu / EMU_PER_INCH, 4)],
        "slide_size_mm": [round(w_emu / EMU_PER_MM, 2), round(h_emu / EMU_PER_MM, 2)],
        "publication_width_mm": round(pub_w_mm, 2),
        "font_scale": round(font_scale, 4),
        "counts": {
            "shapes": shape_count,
            "images": image_count,
            "connectors": connector_count,
        },
        "inspection": inspection,
    }


# ---------------------------------------------------------------------------
# Subcommand 2: inspect
# ---------------------------------------------------------------------------


def _collect_shape_text(node: ET._Element) -> str:
    tx_body = node.find("p:txBody", NS)
    if tx_body is None:
        return ""
    paras = []
    for p in tx_body.findall("a:p", NS):
        parts = [(t.text or "") for t in p.findall(".//a:t", NS)]
        paras.append("".join(parts))
    return "\n".join(paras)


def inspect_pptx(
    source: Path,
    *,
    pub_width_mm: float | None = None,
    min_body_pt: float = 7.5,
    min_script_pt: float = 5.0,
) -> dict[str, Any]:
    parts = _load_pptx_parts(source)
    pres = parse_xml_safe(parts["ppt/presentation.xml"])
    sld_sz = pres.find("p:sldSz", NS)
    if sld_sz is None:
        raise ValueError("Invalid PPTX: missing p:sldSz")
    slide_cx = int(sld_sz.get("cx", "0"))
    slide_cy = int(sld_sz.get("cy", "0"))
    slide_w_mm = slide_cx / EMU_PER_MM
    slide_h_mm = slide_cy / EMU_PER_MM

    effective_pub_mm = float(pub_width_mm) if pub_width_mm is not None else slide_w_mm
    if not math.isfinite(effective_pub_mm) or effective_pub_mm <= 0:
        raise ValueError(f"Invalid pub_width_mm: {effective_pub_mm!r}")
    scale_to_print = effective_pub_mm / slide_w_mm if slide_w_mm > 0 else 1.0

    ordered_slides = _ordered_slide_parts(parts)
    slides_report: list[dict[str, Any]] = []
    all_errors: list[str] = []
    all_warnings: list[str] = []

    tolerance_emu = round(0.02 * EMU_PER_INCH)

    for slide_num, part in enumerate(ordered_slides, start=1):
        root = parse_xml_safe(parts[part])
        sp_tree = root.find("p:cSld/p:spTree", NS)
        if sp_tree is None:
            all_errors.append(f"slide {slide_num}: missing p:spTree")
            continue

        objects: list[dict[str, Any]] = []
        connectors: list[dict[str, Any]] = []
        id_to_entry: dict[str, dict[str, Any]] = {}
        seen_ids: dict[str, int] = {}
        slide_errors: list[str] = []
        slide_warnings: list[str] = []
        fonts_used: set[str] = set()
        printed_pts: list[float] = []
        small_text: list[dict[str, Any]] = []
        unresolved_inherited_size_runs = 0

        raw_nodes = list(_iter_slide_objects(sp_tree))
        for node, parent_group in raw_nodes:
            cnv = _node_cnvpr(node)
            sid = cnv.get("id", "") if cnv is not None else ""
            sname = cnv.get("name", "") if cnv is not None else ""
            tag = local_tag(node)
            kind = "textbox" if _is_textbox_sp(node) else tag
            geom = _extract_xfrm_geometry(node)

            seen_ids[sid] = seen_ids.get(sid, 0) + 1
            prst_elem = node.find("p:spPr/a:prstGeom", NS)
            prst_name = prst_elem.get("prst") if prst_elem is not None else None

            entry: dict[str, Any] = {
                "id": sid,
                "name": sname,
                "kind": kind,
                "prst": prst_name,
                "parent_group": parent_group,
                "geometry_emu": geom,
                "bounds_in": (
                    [
                        round(geom["x"] / EMU_PER_INCH, 4),
                        round(geom["y"] / EMU_PER_INCH, 4),
                        round(geom["cx"] / EMU_PER_INCH, 4),
                        round(geom["cy"] / EMU_PER_INCH, 4),
                    ]
                    if geom is not None
                    else None
                ),
            }
            if tag == "sp":
                entry["text"] = _collect_shape_text(node)
                entry["has_visible_fill"] = _shape_has_visible_fill(node)
                entry["has_visible_stroke"] = _shape_has_visible_stroke(node)
            elif tag == "cxnSp":
                entry["has_visible_stroke"] = _shape_has_visible_stroke(node)

            objects.append(entry)
            id_to_entry[sid] = entry

            # Canvas bounds check for top-level objects
            if parent_group is None and geom is not None:
                if (
                    geom["x"] < -tolerance_emu
                    or geom["y"] < -tolerance_emu
                    or geom["x"] + geom["cx"] > slide_cx + tolerance_emu
                    or geom["y"] + geom["cy"] > slide_cy + tolerance_emu
                ):
                    slide_warnings.append(f"object {sname!r} (id={sid}) extends outside slide canvas")

            # Typography audit at target publication width
            # Resolves explicit run rPr, paragraph pPr/defRPr, and shape lstStyle/lvlNpPr/defRPr;
            # warns if non-empty runs still rely on layout/master/theme inheritance.
            if tag == "sp":
                tx_body = node.find("p:txBody", NS)
                if tx_body is not None:
                    for para in tx_body.findall("a:p", NS):
                        inherited_sources = _inherited_rpr_sources(tx_body, para)
                        for run in para:
                            if local_tag(run) not in {"r", "fld"}:
                                continue
                            t_node = run.find("a:t", NS)
                            r_text = (t_node.text or "") if t_node is not None else ""
                            if not r_text.strip():
                                continue
                            r_pr = run.find("a:rPr", NS)
                            rpr_chain = ([r_pr] if r_pr is not None else []) + inherited_sources
                            for ftag in ("latin", "ea"):
                                for src_rpr in rpr_chain:
                                    fe = src_rpr.find(f"a:{ftag}", NS)
                                    if fe is not None and fe.get("typeface"):
                                        fonts_used.add(fe.get("typeface", ""))
                                        break
                            sz_attr = None
                            for src_rpr in rpr_chain:
                                if src_rpr.get("sz") is not None:
                                    sz_attr = src_rpr.get("sz")
                                    break
                            if sz_attr is None:
                                unresolved_inherited_size_runs += 1
                                continue
                            declared_pt = int(sz_attr) / 100.0
                            baseline = 0
                            for src_rpr in rpr_chain:
                                if src_rpr.get("baseline") is not None:
                                    baseline = int(src_rpr.get("baseline", "0"))
                                    break
                            if baseline != 0:
                                eff_pt = round(declared_pt * scale_to_print * 0.65, 2)
                                printed_pts.append(eff_pt)
                                if eff_pt < min_script_pt:
                                    small_text.append(
                                        {
                                            "id": sid,
                                            "name": sname,
                                            "sample": r_text.strip()[:24],
                                            "declared_pt": declared_pt,
                                            "effective_printed_pt": eff_pt,
                                            "script": True,
                                        }
                                    )
                                    slide_warnings.append(
                                        f"small script text (~{eff_pt:.2f} pt < {min_script_pt:.1f} pt at "
                                        f"{effective_pub_mm:.1f} mm) in {sname!r}: {r_text.strip()[:24]!r}"
                                    )
                            else:
                                printed_pt = round(declared_pt * scale_to_print, 2)
                                printed_pts.append(printed_pt)
                                if printed_pt < min_body_pt:
                                    small_text.append(
                                        {
                                            "id": sid,
                                            "name": sname,
                                            "sample": r_text.strip()[:24],
                                            "declared_pt": declared_pt,
                                            "effective_printed_pt": printed_pt,
                                            "script": False,
                                        }
                                    )
                                    slide_warnings.append(
                                        f"small text ({printed_pt:.2f} pt < {min_body_pt:.1f} pt at "
                                        f"{effective_pub_mm:.1f} mm) in {sname!r}: {r_text.strip()[:24]!r}"
                                    )

        if unresolved_inherited_size_runs > 0:
            slide_warnings.append(
                f"{unresolved_inherited_size_runs} non-empty text run(s) inherit font size from slide "
                f"layout/master/theme (not resolved by inspect); verify printed readability in PowerPoint render"
            )

        for sid, count in seen_ids.items():
            if count > 1:
                slide_errors.append(f"duplicate shape id {sid!r} ({count} occurrences)")

        # Connector endpoint inspection
        for node, _ in raw_nodes:
            if local_tag(node) != "cxnSp":
                continue
            cnv = _node_cnvpr(node)
            cid = cnv.get("id", "") if cnv is not None else ""
            cname = cnv.get("name", "") if cnv is not None else ""
            st = node.find("p:nvCxnSpPr/p:cNvCxnSpPr/a:stCxn", NS)
            en = node.find("p:nvCxnSpPr/p:cNvCxnSpPr/a:endCxn", NS)
            prst_elem = node.find("p:spPr/a:prstGeom", NS)
            cprst = prst_elem.get("prst") if prst_elem is not None else None

            from_id = st.get("id") if st is not None else None
            from_idx = st.get("idx") if st is not None else None
            to_id = en.get("id") if en is not None else None
            to_idx = en.get("idx") if en is not None else None

            dangling_reasons: list[str] = []
            if not from_id or from_id not in id_to_entry:
                dangling_reasons.append("missing_from")
            if not to_id or to_id not in id_to_entry:
                dangling_reasons.append("missing_to")

            attached_to_group = False
            for ref_id in (from_id, to_id):
                if ref_id and ref_id in id_to_entry:
                    target_entry = id_to_entry[ref_id]
                    if target_entry["kind"] == "grpSp" or target_entry["parent_group"] is not None:
                        attached_to_group = True

            if dangling_reasons:
                slide_errors.append(
                    f"connector {cname!r} (id={cid}) has dangling endpoint(s): {', '.join(dangling_reasons)}"
                )
            if attached_to_group:
                slide_warnings.append(
                    f"connector {cname!r} (id={cid}) attaches to a grouped shape; glue stability in PowerPoint is unverified"
                )

            connectors.append(
                {
                    "id": cid,
                    "name": cname,
                    "prst": cprst,
                    "from_id": from_id,
                    "from_name": id_to_entry[from_id]["name"] if from_id in id_to_entry else None,
                    "from_idx": from_idx,
                    "to_id": to_id,
                    "to_name": id_to_entry[to_id]["name"] if to_id in id_to_entry else None,
                    "to_idx": to_idx,
                    "dangling": bool(dangling_reasons),
                    "attached_to_group": attached_to_group,
                }
            )

        slides_report.append(
            {
                "slide": slide_num,
                "part": part,
                "object_count": len(objects),
                "connector_count": len(connectors),
                "objects": objects,
                "connectors": connectors,
                "typography": {
                    "scope": "explicit run rPr, paragraph defRPr, and shape lstStyle (excluding layout/master/theme cascade)",
                    "publication_width_mm": round(effective_pub_mm, 2),
                    "scale_to_print": round(scale_to_print, 4),
                    "fonts": sorted(fonts_used),
                    "printed_pt_range": [min(printed_pts), max(printed_pts)] if printed_pts else None,
                    "small_text": small_text,
                    "unresolved_inherited_size_runs": unresolved_inherited_size_runs,
                },
                "errors": slide_errors,
                "warnings": slide_warnings,
            }
        )
        all_errors.extend(f"slide {slide_num}: {e}" for e in slide_errors)
        all_warnings.extend(f"slide {slide_num}: {w}" for w in slide_warnings)

    return {
        "file": str(source.resolve()),
        "sha256": sha256_file(source),
        "slide_size_in": [round(slide_cx / EMU_PER_INCH, 4), round(slide_cy / EMU_PER_INCH, 4)],
        "slide_size_mm": [round(slide_w_mm, 2), round(slide_h_mm, 2)],
        "publication_width_mm": round(effective_pub_mm, 2),
        "scale_to_print": round(scale_to_print, 4),
        "slides": slides_report,
        "errors": all_errors,
        "warnings": all_warnings,
        "passed": not all_errors,
    }


# ---------------------------------------------------------------------------
# Subcommand 3: format (conservative format-only patching)
# ---------------------------------------------------------------------------


def _snapshot_all_geometries(parts: dict[str, bytes]) -> dict[tuple[str, str], dict[str, Any] | None]:
    snap: dict[tuple[str, str], dict[str, Any] | None] = {}
    for part in _ordered_slide_parts(parts):
        root = parse_xml_safe(parts[part])
        sp_tree = root.find("p:cSld/p:spTree", NS)
        if sp_tree is None:
            continue
        for node, _ in _iter_slide_objects(sp_tree):
            cnv = _node_cnvpr(node)
            sid = cnv.get("id", "") if cnv is not None else ""
            snap[(part, sid)] = _extract_xfrm_geometry(node)
    return snap


def _match_selector(node: ET._Element, parent_group: str | None, selector: dict[str, Any]) -> bool:
    if not selector:
        raise ValueError("Each format rule must provide an explicit non-empty 'selector'")
    include_grouped = bool(selector.get("include_grouped", False))
    if parent_group is not None and not include_grouped:
        return False

    cnv = _node_cnvpr(node)
    sid = cnv.get("id", "") if cnv is not None else ""
    sname = cnv.get("name", "") if cnv is not None else ""
    tag = local_tag(node)
    if tag == "sp":
        nkind = "textbox" if _is_textbox_sp(node) else "shape"
    elif tag == "cxnSp":
        nkind = "connector"
    else:
        return False  # Never format-patch pic/grpSp/graphicFrame directly

    has_constraint = False
    if selector.get("all_on_slide") is True:
        has_constraint = True
    if "ids" in selector:
        has_constraint = True
        if sid not in {str(x) for x in selector["ids"]}:
            return False
    if "names" in selector:
        has_constraint = True
        if sname not in set(selector["names"]):
            return False
    if "name_prefix" in selector:
        has_constraint = True
        if not sname.startswith(str(selector["name_prefix"])):
            return False
    if "name_regex" in selector:
        has_constraint = True
        if re.search(str(selector["name_regex"]), sname) is None:
            return False
    if "kinds" in selector:
        has_constraint = True
        allowed = set(selector["kinds"])
        invalid = allowed - {"shape", "textbox", "connector"}
        if invalid:
            raise ValueError(f"Unsupported selector kinds: {sorted(invalid)}")
        if nkind not in allowed:
            return False

    if not has_constraint:
        raise ValueError(
            "Selector must specify at least one of: ids, names, name_prefix, name_regex, kinds, or all_on_slide=true"
        )
    return True


def _apply_text_format(node: ET._Element, text_fmt: dict[str, Any]) -> dict[str, int]:
    empty_stats = {
        "changed_runs": 0,
        "end_para_updated": 0,
        "skipped_inherited_size_runs": 0,
        "preserved_unscaled_script_runs": 0,
    }
    if local_tag(node) != "sp":
        return empty_stats
    tx_body = node.find("p:txBody", NS)
    if tx_body is None:
        return empty_stats

    font_family = text_fmt.get("font_family")
    ea_font = text_fmt.get("east_asian_font")
    font_pt = text_fmt.get("font_pt")
    font_scale = text_fmt.get("font_scale")
    color = text_fmt.get("color")
    preserve_script_ratio = bool(text_fmt.get("preserve_script_ratio", True))

    if font_pt is not None and font_scale is not None:
        raise ValueError("Specify only one of text.font_pt or text.font_scale")

    target_sz: int | None = None
    if font_pt is not None:
        target_sz = _font_pt_to_sz(font_pt, label="text.font_pt")
    scale_factor: float | None = None
    if font_scale is not None:
        if isinstance(font_scale, bool) or not isinstance(font_scale, (int, float)) or not math.isfinite(font_scale):
            raise ValueError(f"text.font_scale must be a finite number, got {font_scale!r}")
        scale_factor = float(font_scale)
        if scale_factor <= 0.0:
            raise ValueError(f"text.font_scale must be positive, got {font_scale!r}")

    stats = dict(empty_stats)
    for para in tx_body.findall("a:p", NS):
        runs = [c for c in para if local_tag(c) in {"r", "fld"}]
        inherited_sources = _inherited_rpr_sources(tx_body, para)

        # Determine base body sz in this paragraph for proportional subscript preservation
        body_sizes: list[int] = []
        for r in runs:
            rpr = r.find("a:rPr", NS)
            if rpr is not None and rpr.get("sz") and int(rpr.get("baseline", "0")) == 0:
                body_sizes.append(int(rpr.get("sz", "0")))
        if not body_sizes:
            for src_rpr in inherited_sources:
                if src_rpr.get("sz") is not None:
                    body_sizes.append(int(src_rpr.get("sz", "0")))
                    break
        base_sz = max(body_sizes) if body_sizes else None

        for r in runs:
            t_elem = r.find("a:t", NS)
            if t_elem is None or not (t_elem.text or ""):
                continue
            rpr = r.find("a:rPr", NS)
            if rpr is None:
                rpr = ET.Element(qname("a", "rPr"))
                r.insert(0, rpr)

            mutated = False
            if target_sz is not None:
                baseline = int(rpr.get("baseline", "0"))
                old_sz = int(rpr.get("sz")) if rpr.get("sz") else None
                if preserve_script_ratio and baseline != 0 and old_sz is not None:
                    if base_sz is not None and base_sz > 0:
                        if old_sz < base_sz:
                            new_sz = round(target_sz * (old_sz / base_sz))
                            if new_sz < MIN_FONT_SZ or new_sz > MAX_FONT_SZ:
                                raise ValueError(f"Scaled script sz={new_sz} outside OOXML ST_TextFontSize range")
                            rpr.set("sz", str(new_sz))
                        else:
                            rpr.set("sz", str(target_sz))
                        mutated = True
                    else:
                        # Body size is layout/theme-inherited; keep existing script sz rather than guessing ratio
                        stats["preserved_unscaled_script_runs"] += 1
                else:
                    rpr.set("sz", str(target_sz))
                    mutated = True
            elif scale_factor is not None:
                if rpr.get("sz"):
                    new_sz = round(int(rpr.get("sz")) * scale_factor)
                    if new_sz < MIN_FONT_SZ or new_sz > MAX_FONT_SZ:
                        raise ValueError(f"Scaled text sz={new_sz} outside OOXML ST_TextFontSize range")
                    rpr.set("sz", str(new_sz))
                    mutated = True
                else:
                    stats["skipped_inherited_size_runs"] += 1

            if font_family is not None:
                _replace_or_insert(
                    rpr,
                    ET.Element(qname("a", "latin"), typeface=str(font_family)),
                    {"latin"},
                    _RPR_ORDER,
                )
                _replace_or_insert(
                    rpr,
                    ET.Element(qname("a", "cs"), typeface=str(font_family)),
                    {"cs"},
                    _RPR_ORDER,
                )
                mutated = True

            if ea_font is not None:
                _replace_or_insert(
                    rpr,
                    ET.Element(qname("a", "ea"), typeface=str(ea_font)),
                    {"ea"},
                    _RPR_ORDER,
                )
                mutated = True

            if color is not None:
                _replace_or_insert(rpr, _make_solid_fill(str(color)), _FILL_TAGS, _RPR_ORDER)
                mutated = True

            if mutated:
                stats["changed_runs"] += 1

        # Keep paragraph end marker in sync (including empty paragraphs) so typing in PowerPoint inherits updates
        end_rpr = para.find("a:endParaRPr", NS)
        if end_rpr is not None:
            end_mutated = False
            if target_sz is not None:
                end_rpr.set("sz", str(target_sz))
                end_mutated = True
            elif scale_factor is not None and end_rpr.get("sz"):
                new_end_sz = round(int(end_rpr.get("sz")) * scale_factor)
                if new_end_sz < MIN_FONT_SZ or new_end_sz > MAX_FONT_SZ:
                    raise ValueError(f"Scaled endParaRPr sz={new_end_sz} outside OOXML ST_TextFontSize range")
                end_rpr.set("sz", str(new_end_sz))
                end_mutated = True
            if font_family is not None:
                _replace_or_insert(
                    end_rpr,
                    ET.Element(qname("a", "latin"), typeface=str(font_family)),
                    {"latin"},
                    _RPR_ORDER,
                )
                _replace_or_insert(
                    end_rpr,
                    ET.Element(qname("a", "cs"), typeface=str(font_family)),
                    {"cs"},
                    _RPR_ORDER,
                )
                end_mutated = True
            if ea_font is not None:
                _replace_or_insert(
                    end_rpr,
                    ET.Element(qname("a", "ea"), typeface=str(ea_font)),
                    {"ea"},
                    _RPR_ORDER,
                )
                end_mutated = True
            if color is not None:
                _replace_or_insert(end_rpr, _make_solid_fill(str(color)), _FILL_TAGS, _RPR_ORDER)
                end_mutated = True
            if end_mutated:
                stats["end_para_updated"] += 1

    return stats


def _apply_stroke_format(node: ET._Element, stroke_fmt: dict[str, Any]) -> bool:
    sp_pr = node.find("p:spPr", NS)
    if sp_pr is None:
        return False

    add_if_missing = bool(stroke_fmt.get("add_if_missing", False))
    if local_tag(node) == "sp" and not _shape_has_visible_stroke(node) and not add_if_missing:
        return False

    ln = sp_pr.find("a:ln", NS)
    if ln is None:
        ln = ET.Element(qname("a", "ln"))
        _insert_ordered(sp_pr, ln, _SPPR_ORDER)

    if stroke_fmt.get("none") is True:
        _replace_or_insert(ln, ET.Element(qname("a", "noFill")), _FILL_TAGS, _LN_ORDER)
        return True

    mutated = False
    if "width_pt" in stroke_fmt:
        ln.set("w", str(_stroke_pt_to_emu(stroke_fmt["width_pt"], label="stroke.width_pt")))
        mutated = True
    if "color" in stroke_fmt:
        _replace_or_insert(ln, _make_solid_fill(str(stroke_fmt["color"])), _FILL_TAGS, _LN_ORDER)
        mutated = True
    if "dash" in stroke_fmt:
        dkey = str(stroke_fmt["dash"])
        if dkey not in DASH_STYLES:
            raise ValueError(f"Unsupported stroke.dash {dkey!r}")
        _replace_or_insert(
            ln,
            ET.Element(qname("a", "prstDash"), val=DASH_STYLES[dkey]),
            _DASH_TAGS,
            _LN_ORDER,
        )
        mutated = True
    return mutated


def _apply_fill_format(node: ET._Element, fill_fmt: dict[str, Any]) -> bool:
    if local_tag(node) != "sp":
        return False
    sp_pr = node.find("p:spPr", NS)
    if sp_pr is None:
        return False

    add_if_missing = bool(fill_fmt.get("add_if_missing", False))
    if not _shape_has_visible_fill(node) and not add_if_missing:
        return False

    if fill_fmt.get("none") is True:
        _replace_or_insert(sp_pr, ET.Element(qname("a", "noFill")), _FILL_TAGS, _SPPR_ORDER)
        return True
    if "color" in fill_fmt:
        _replace_or_insert(
            sp_pr,
            _make_solid_fill(str(fill_fmt["color"]), fill_fmt.get("alpha_pct")),
            _FILL_TAGS,
            _SPPR_ORDER,
        )
        return True
    return False


def _apply_arrow_format(node: ET._Element, arrow_fmt: dict[str, Any]) -> bool:
    if local_tag(node) != "cxnSp":
        return False
    sp_pr = node.find("p:spPr", NS)
    if sp_pr is None:
        return False
    ln = sp_pr.find("a:ln", NS)
    if ln is None:
        ln = ET.Element(qname("a", "ln"))
        _insert_ordered(sp_pr, ln, _SPPR_ORDER)

    mutated = False
    if "head" in arrow_fmt:
        _replace_or_insert(ln, _make_arrow_end("headEnd", arrow_fmt["head"]), {"headEnd"}, _LN_ORDER)
        mutated = True
    if "tail" in arrow_fmt:
        _replace_or_insert(ln, _make_arrow_end("tailEnd", arrow_fmt["tail"]), {"tailEnd"}, _LN_ORDER)
        mutated = True
    return mutated


def format_pptx(
    source: Path,
    destination: Path,
    plan: dict[str, Any],
    *,
    overwrite: bool = False,
) -> dict[str, Any]:
    src_resolved = source.resolve()
    dst_resolved = destination.resolve()
    if src_resolved == dst_resolved:
        raise ValueError("Refusing to overwrite input PPTX in place; pass a distinct output path")

    source_raw = src_resolved.read_bytes()
    source_sha = sha256_bytes(source_raw)
    if "expected_source_sha256" in plan and plan["expected_source_sha256"] != source_sha:
        raise ValueError("Source PPTX SHA-256 changed since inspection; re-inspect latest saved file")

    rules = plan.get("rules")
    if not isinstance(rules, list) or not rules:
        raise ValueError("Format plan must contain a non-empty 'rules' list")

    original_parts = _load_pptx_parts(src_resolved)
    before_geom = _snapshot_all_geometries(original_parts)
    ordered_slides = _ordered_slide_parts(original_parts)

    working_parts = dict(original_parts)
    parsed_roots: dict[str, ET._Element] = {}
    changes: list[dict[str, Any]] = []
    warnings: list[str] = []

    for rule_idx, rule in enumerate(rules):
        selector = rule.get("selector")
        if not isinstance(selector, dict):
            raise ValueError(f"Rule {rule_idx}: missing selector dict")
        slides_sel = rule.get("slides", "all")
        if slides_sel == "all":
            target_slide_nums = list(range(1, len(ordered_slides) + 1))
        elif isinstance(slides_sel, list) and all(
            isinstance(n, int) and not isinstance(n, bool) and 1 <= n <= len(ordered_slides)
            for n in slides_sel
        ):
            target_slide_nums = slides_sel
        else:
            raise ValueError(f"Rule {rule_idx}: invalid slides selector {slides_sel!r}")

        text_fmt = rule.get("text")
        stroke_fmt = rule.get("stroke")
        fill_fmt = rule.get("fill")
        arrow_fmt = rule.get("arrow")
        if not any(x is not None for x in (text_fmt, stroke_fmt, fill_fmt, arrow_fmt)):
            raise ValueError(f"Rule {rule_idx}: specify at least one of text, stroke, fill, or arrow")

        for slide_num in target_slide_nums:
            part = ordered_slides[slide_num - 1]
            if part not in parsed_roots:
                parsed_roots[part] = parse_xml_safe(working_parts[part])
            root = parsed_roots[part]
            sp_tree = root.find("p:cSld/p:spTree", NS)
            if sp_tree is None:
                continue

            for node, parent_group in _iter_slide_objects(sp_tree):
                if not _match_selector(node, parent_group, selector):
                    continue
                cnv = _node_cnvpr(node)
                sid = cnv.get("id", "") if cnv is not None else ""
                sname = cnv.get("name", "") if cnv is not None else ""
                applied: dict[str, Any] = {}

                if text_fmt is not None:
                    t_stats = _apply_text_format(node, text_fmt)
                    if t_stats["changed_runs"] > 0:
                        applied["text_runs"] = t_stats["changed_runs"]
                    if t_stats["end_para_updated"] > 0:
                        applied["end_para_rpr"] = t_stats["end_para_updated"]
                    if t_stats["skipped_inherited_size_runs"] > 0:
                        warnings.append(
                            f"slide {slide_num} {sname!r} (id={sid}): {t_stats['skipped_inherited_size_runs']} run(s) had inherited "
                            f"font size (no explicit sz) and were skipped by text.font_scale"
                        )
                    if t_stats["preserved_unscaled_script_runs"] > 0:
                        warnings.append(
                            f"slide {slide_num} {sname!r} (id={sid}): {t_stats['preserved_unscaled_script_runs']} baseline script "
                            f"run(s) kept original sz because body size is layout/theme-inherited; pass preserve_script_ratio=false to force font_pt"
                        )
                if stroke_fmt is not None and _apply_stroke_format(node, stroke_fmt):
                    applied["stroke"] = True
                if fill_fmt is not None and _apply_fill_format(node, fill_fmt):
                    applied["fill"] = True
                if arrow_fmt is not None and _apply_arrow_format(node, arrow_fmt):
                    applied["arrow"] = True

                if applied:
                    changes.append(
                        {
                            "rule": rule_idx,
                            "slide": slide_num,
                            "part": part,
                            "id": sid,
                            "name": sname,
                            "applied": applied,
                        }
                    )

    if not changes:
        warnings.append("no_matching_objects: format plan produced zero object changes")

    modified_parts: list[str] = []
    for part, root in parsed_roots.items():
        if any(c["part"] == part for c in changes):
            working_parts[part] = serialize_xml(root)
            modified_parts.append(part)

    # Strict byte-identity check on every untouched ZIP entry
    untouched = [k for k in original_parts if k not in modified_parts]
    for k in untouched:
        if working_parts[k] != original_parts[k]:
            raise RuntimeError(f"Internal invariant failed: untouched ZIP entry {k!r} was modified")

    # Strict geometry invariance proof before writing
    after_geom = _snapshot_all_geometries(working_parts)
    if before_geom != after_geom:
        raise RuntimeError("Internal invariant failed: object geometry changed during format-only patch")

    _write_pptx_parts(working_parts, dst_resolved, overwrite=overwrite)
    # Re-verify source file stayed untouched
    if sha256_file(src_resolved) != source_sha:
        raise RuntimeError("Internal invariant failed: source PPTX hash changed")

    return {
        "ok": True,
        "source_pptx": str(src_resolved),
        "source_sha256": source_sha,
        "output_pptx": str(dst_resolved),
        "output_sha256": sha256_file(dst_resolved),
        "matched_object_changes": len(changes),
        "changes": changes,
        "warnings": warnings,
        "modified_parts": sorted(modified_parts),
        "modified_parts_note": "Modified slide XML parts are re-serialized by lxml; all other unpacked package part contents remain byte-identical (ZIP container is repacked).",
        "untouched_package_parts_byte_identical": len(untouched),
        "geometry_invariance_verified": True,
        "post_format_visual_review_required": True,
    }


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_build = sub.add_parser("build", help="Generate an IEEE-scale native editable PPTX draft from JSON")
    p_build.add_argument("--spec", required=True, type=Path, help="Path to JSON figure specification")
    p_build.add_argument("--output", required=True, type=Path, help="Path to new output .pptx")
    p_build.add_argument("--overwrite", action="store_true", help="Allow overwriting an existing output path")

    p_inspect = sub.add_parser("inspect", help="Read-only audit of objects, connectors, and printed font sizes")
    p_inspect.add_argument("source", type=Path, help="Path to .pptx to inspect")
    p_inspect.add_argument("--pub-width-mm", type=float, default=None, help="Target publication width in mm (defaults to slide width)")
    p_inspect.add_argument("--min-body-pt", type=float, default=7.5, help="Minimum printed body font size in pt")
    p_inspect.add_argument("--min-script-pt", type=float, default=5.0, help="Minimum effective printed sub/superscript size in pt")

    p_fmt = sub.add_parser("format", help="Conservative format-only patch preserving exact coordinates")
    p_fmt.add_argument("source", type=Path, help="Path to existing user-saved .pptx (never modified)")
    p_fmt.add_argument("output", type=Path, help="Path to new output .pptx")
    p_fmt.add_argument("--plan", required=True, type=Path, help="Path to JSON format plan")
    p_fmt.add_argument("--overwrite", action="store_true", help="Allow overwriting an existing output path")

    args = parser.parse_args(argv)

    if args.cmd == "build":
        spec_path = args.spec.resolve()
        spec = json.loads(spec_path.read_text(encoding="utf-8-sig"))
        result = build_schematic(spec, args.output, base_dir=spec_path.parent, overwrite=args.overwrite)
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0 if result["ok"] else 1

    if args.cmd == "inspect":
        result = inspect_pptx(
            args.source,
            pub_width_mm=args.pub_width_mm,
            min_body_pt=args.min_body_pt,
            min_script_pt=args.min_script_pt,
        )
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0 if result["passed"] else 1

    if args.cmd == "format":
        plan = json.loads(args.plan.resolve().read_text(encoding="utf-8-sig"))
        result = format_pptx(args.source, args.output, plan, overwrite=args.overwrite)
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0

    return 2


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as exc:
        print(json.dumps({"ok": False, "error": f"{type(exc).__name__}: {exc}"}, ensure_ascii=False), file=sys.stderr)
        raise SystemExit(1)

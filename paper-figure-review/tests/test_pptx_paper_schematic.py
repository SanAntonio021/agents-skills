from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
import zipfile
from io import BytesIO
from pathlib import Path

from lxml import etree as ET
from PIL import Image
from pptx import Presentation
import pytest


SKILL_ROOT = Path(__file__).resolve().parents[1]
PPTX_VALIDATE = SKILL_ROOT.parent / "pptx" / "scripts" / "office" / "validate.py"

sys.path.insert(0, str(SKILL_ROOT / "scripts"))
import pptx_paper_schematic as pps  # noqa: E402


def _make_png(path: Path, size: tuple[int, int] = (48, 32), color: tuple[int, int, int] = (40, 110, 180)) -> Path:
    img = Image.new("RGB", size, color)
    img.save(path, format="PNG")
    return path


def _sample_spec(img_path: Path | None = None) -> dict:
    nodes = [
        {
            "id": "tx_zone",
            "kind": "dashed_box",
            "x": 0.10,
            "y": 0.10,
            "w": 3.30,
            "h": 1.85,
            "stroke": "#436D91",
            "valign": "top",
            "align": "left",
            "text": "THz TX",
            "bold": True,
            "font_pt": 8.5,
        },
        {
            "id": "dac",
            "kind": "round_rect",
            "corner_radius": 0.12,
            "x": 0.22,
            "y": 0.50,
            "w": 0.72,
            "h": 0.42,
            "fill": "#E4EEF7",
            "stroke": "#436D91",
            "runs": [
                {"text": "DAC", "bold": True},
                {"text": " (IF)"},
            ],
        },
        {
            "id": "mixer",
            "kind": "ellipse",
            "x": 1.24,
            "y": 0.51,
            "w": 0.40,
            "h": 0.40,
            "fill": "#FFFFFF",
            "stroke": "#111111",
            "text": "×",
            "bold": True,
            "font_pt": 10.0,
        },
        {
            "id": "lo",
            "kind": "box",
            "x": 1.11,
            "y": 1.28,
            "w": 0.66,
            "h": 0.38,
            "fill": "#FAECD7",
            "stroke": "#A36E26",
            "runs": [
                {"text": "f", "italic": True},
                {"text": "LO", "subscript": True},
                {"text": " Src"},
            ],
        },
        {
            "id": "coupler",
            "kind": "diamond",
            "x": 1.98,
            "y": 0.47,
            "w": 0.50,
            "h": 0.48,
            "fill": "#E2F0E9",
            "stroke": "#427462",
            "text": "Cpl",
        },
        {
            "id": "lbl_note",
            "kind": "textbox",
            "x": 2.58,
            "y": 1.22,
            "w": 0.78,
            "h": 0.30,
            "runs": [
                {"text": "f", "italic": True},
                {"text": "c", "subscript": True},
                {"text": "=300 GHz"},
            ],
            "font_pt": 8.0,
        },
    ]
    if img_path is not None:
        nodes.append(
            {
                "id": "photo_panel",
                "kind": "image",
                "path": str(img_path),
                "x": 2.66,
                "y": 0.48,
                "w": 0.62,
                "h": 0.44,
            }
        )
    return {
        "canvas": {
            "preset": "ieee-single",
            "height_in": 2.05,
            "units": "in",
            "default_font": "Times New Roman",
            "default_font_pt": 8.5,
            "default_stroke_pt": 0.75,
        },
        "nodes": nodes,
        "connectors": [
            {"id": "c_dac_mix", "from": "dac", "from_side": "right", "to": "mixer", "to_side": "left"},
            {"id": "c_lo_mix", "from": "lo", "from_side": "top", "to": "mixer", "to_side": "bottom"},
            {"id": "c_mix_cpl", "from": "mixer", "from_side": "right", "to": "coupler", "to_side": "left", "style": "elbow"},
        ],
    }


def _run_ooxml_validate(pptx_path: Path) -> None:
    if not PPTX_VALIDATE.is_file():
        pytest.skip("sibling pptx validator not present")
    proc = subprocess.run(
        [sys.executable, "-B", str(PPTX_VALIDATE), str(pptx_path)],
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    assert proc.returncode == 0, f"validate.py failed:\nSTDOUT: {proc.stdout}\nSTDERR: {proc.stderr}"


def test_build_single_column_1to1_and_ellipse_8site_anchors(tmp_path: Path):
    img = _make_png(tmp_path / "device.png")
    out = tmp_path / "single_v01.pptx"
    res = pps.build_schematic(_sample_spec(img), out)

    assert res["ok"] is True
    assert res["slide_size_in"] == [3.5, 2.05]
    assert res["slide_size_mm"] == [88.9, 52.07]
    assert res["publication_width_mm"] == 88.9
    assert res["font_scale"] == 1.0
    assert res["counts"] == {"shapes": 6, "images": 1, "connectors": 3}

    # Verify verified ellipse 8-site indices (left=2, bottom=4, right=6)
    conns = {c["name"]: c for c in res["inspection"]["slides"][0]["connectors"]}
    assert conns["c_dac_mix"]["from_idx"] == "3"
    assert conns["c_dac_mix"]["to_idx"] == "2"
    assert conns["c_lo_mix"]["from_idx"] == "0"
    assert conns["c_lo_mix"]["to_idx"] == "4"
    assert conns["c_mix_cpl"]["from_idx"] == "6"
    assert conns["c_mix_cpl"]["to_idx"] == "1"
    assert conns["c_mix_cpl"]["prst"] == "bentConnector3"
    assert all(not c["dangling"] and not c["attached_to_group"] for c in conns.values())
    assert res["inspection"]["warnings"] == []
    assert res["inspection"]["errors"] == []

    _run_ooxml_validate(out)


def test_build_scaled_canvas_scales_font_for_publication_width(tmp_path: Path):
    spec = {
        "canvas": {
            "preset": "custom",
            "width_in": 7.0,
            "height_in": 4.0,
            "publication_width_mm": 88.9,  # 2x scaled canvas for single-column
            "default_font_pt": 8.0,
        },
        "nodes": [
            {"id": "a", "kind": "box", "x": 0.5, "y": 1.0, "w": 2.0, "h": 1.0, "text": "Module A"},
        ],
    }
    out = tmp_path / "scaled.pptx"
    res = pps.build_schematic(spec, out)
    assert res["font_scale"] == 2.0
    # At publication_width_mm=88.9, effective printed size should read back as 8.0 pt
    typo = res["inspection"]["slides"][0]["typography"]
    assert typo["printed_pt_range"] == [8.0, 8.0]
    assert res["inspection"]["warnings"] == []
    _run_ooxml_validate(out)


def test_build_rejects_unverified_glue_endpoints(tmp_path: Path):
    for bad_node in (
        {"id": "rot_box", "kind": "box", "x": 0.2, "y": 0.5, "w": 0.6, "h": 0.4, "rotation_deg": 45},
        {"id": "tri", "kind": "triangle", "x": 0.2, "y": 0.5, "w": 0.6, "h": 0.4},
        {"id": "txt", "kind": "textbox", "x": 0.2, "y": 0.5, "w": 0.6, "h": 0.4, "text": "L"},
    ):
        spec = {
            "canvas": {"preset": "ieee-single", "height_in": 2.0},
            "nodes": [
                bad_node,
                {"id": "ok", "kind": "box", "x": 1.5, "y": 0.5, "w": 0.6, "h": 0.4},
            ],
            "connectors": [{"id": "c1", "from": bad_node["id"], "to": "ok"}],
        }
        with pytest.raises(ValueError, match="not a verified glue-supported"):
            pps.build_schematic(spec, tmp_path / f"bad_{bad_node['id']}.pptx")


def test_format_preserves_geometry_source_subscripts_mixed_runs_and_borderless(tmp_path: Path):
    src = tmp_path / "user_edited.pptx"
    pps.build_schematic(_sample_spec(), src)

    # Inject a pre-shrunk subscript run (6.5 pt vs 8.5 pt body) to verify proportional scaling
    parts = pps._load_pptx_parts(src)
    slide_root = pps.parse_xml_safe(parts["ppt/slides/slide1.xml"])
    for sp in slide_root.findall(".//p:sp", pps.NS):
        cnv = sp.find("p:nvSpPr/p:cNvPr", pps.NS)
        if cnv is not None and cnv.get("name") == "lo":
            for r in sp.findall(".//a:r", pps.NS):
                t = r.find("a:t", pps.NS)
                if t is not None and t.text == "LO":
                    r.find("a:rPr", pps.NS).set("sz", "650")
    parts["ppt/slides/slide1.xml"] = pps.serialize_xml(slide_root)
    pps._write_pptx_parts(parts, src, overwrite=True)

    src_sha_before = pps.sha256_file(src)
    before_parts = pps._load_pptx_parts(src)
    before_geom = pps._snapshot_all_geometries(before_parts)

    dst = tmp_path / "formatted_v02.pptx"
    plan = {
        "expected_source_sha256": src_sha_before,
        "rules": [
            {
                "slides": [1],
                "selector": {"all_on_slide": True},
                "text": {"font_family": "Arial", "font_pt": 9.0, "color": "#000000"},
                "stroke": {"width_pt": 1.0},
                "fill": {"color": "#F7F9FC"},
            },
            {
                "slides": [1],
                "selector": {"kinds": ["connector"]},
                "arrow": {"tail": {"type": "stealth", "w": "med", "len": "med"}},
            },
        ],
    }

    receipt = pps.format_pptx(src, dst, plan)
    assert receipt["ok"] is True
    assert receipt["geometry_invariance_verified"] is True
    assert receipt["post_format_visual_review_required"] is True
    assert receipt["warnings"] == []
    assert pps.sha256_file(src) == src_sha_before

    # Untouched unpacked package part contents must be byte-identical
    after_parts = pps._load_pptx_parts(dst)
    assert receipt["modified_parts"] == ["ppt/slides/slide1.xml"]
    for part_name, payload in before_parts.items():
        if part_name != "ppt/slides/slide1.xml":
            assert after_parts[part_name] == payload

    # Exact geometry invariance across all objects
    assert pps._snapshot_all_geometries(after_parts) == before_geom

    # Inspect mutated XML semantics
    after_root = pps.parse_xml_safe(after_parts["ppt/slides/slide1.xml"])
    by_name = {
        pps._node_cnvpr(node).get("name"): node
        for node, _ in pps._iter_slide_objects(after_root.find("p:cSld/p:spTree", pps.NS))
    }

    # Mixed runs on DAC: bold preserved on "DAC", non-bold preserved on " (IF)", font updated to Arial 9pt
    dac_runs = by_name["dac"].findall(".//a:r", pps.NS)
    assert dac_runs[0].find("a:rPr", pps.NS).get("b") == "1"
    assert dac_runs[1].find("a:rPr", pps.NS).get("b") is None
    for r in dac_runs:
        rpr = r.find("a:rPr", pps.NS)
        assert rpr.get("sz") == "900"
        assert rpr.find("a:latin", pps.NS).get("typeface") == "Arial"
    dac_end_rpr = by_name["dac"].find(".//a:endParaRPr", pps.NS)
    assert dac_end_rpr is not None
    assert dac_end_rpr.get("sz") == "900"
    assert dac_end_rpr.find("a:latin", pps.NS).get("typeface") == "Arial"

    # Pre-shrunk subscript on LO scaled proportionally (round(900 * 650 / 850) == 688) and baseline kept
    lo_runs = by_name["lo"].findall(".//a:r", pps.NS)
    assert lo_runs[0].find("a:rPr", pps.NS).get("i") == "1"
    sub_rpr = lo_runs[1].find("a:rPr", pps.NS)
    assert sub_rpr.get("baseline") == "-25000"
    assert sub_rpr.get("sz") == "688"

    # Borderless / unfilled protection: lbl_note keeps no border & no fill; tx_zone keeps no fill!
    assert pps._shape_has_visible_stroke(by_name["lbl_note"]) is False
    assert pps._shape_has_visible_fill(by_name["lbl_note"]) is False
    assert pps._shape_has_visible_fill(by_name["tx_zone"]) is False
    assert pps._shape_has_visible_stroke(by_name["tx_zone"]) is True

    # Connectors got stealth arrowhead and 1.0 pt width
    tail = by_name["c_dac_mix"].find("p:spPr/a:ln/a:tailEnd", pps.NS)
    assert tail is not None and tail.get("type") == "stealth"
    assert by_name["c_dac_mix"].find("p:spPr/a:ln", pps.NS).get("w") == str(pps.EMU_PER_PT)

    _run_ooxml_validate(dst)


def test_format_guards_overwrite_stale_hash_empty_selector(tmp_path: Path):
    src = tmp_path / "base.pptx"
    pps.build_schematic(_sample_spec(), src)

    with pytest.raises(ValueError, match="overwrite input"):
        pps.format_pptx(src, src, {"rules": [{"selector": {"all_on_slide": True}, "stroke": {"width_pt": 1.0}}]})

    with pytest.raises(ValueError, match="SHA-256 changed"):
        pps.format_pptx(
            src,
            tmp_path / "o1.pptx",
            {"expected_source_sha256": "0" * 64, "rules": [{"selector": {"all_on_slide": True}, "stroke": {"width_pt": 1.0}}]},
        )

    with pytest.raises(ValueError, match="explicit non-empty"):
        pps.format_pptx(src, tmp_path / "o2.pptx", {"rules": [{"selector": {}, "stroke": {"width_pt": 1.0}}]})

    # Non-matching selector yields clean warning rather than silent confusion
    res_none = pps.format_pptx(
        src,
        tmp_path / "o3.pptx",
        {"rules": [{"selector": {"names": ["nonexistent"]}, "stroke": {"width_pt": 1.0}}]},
    )
    assert res_none["matched_object_changes"] == 0
    assert any("no_matching_objects" in w for w in res_none["warnings"])
    assert res_none["modified_parts"] == []


def test_inspect_detects_dangling_connector_and_small_font_and_out_of_canvas(tmp_path: Path):
    src = tmp_path / "issues.pptx"
    spec = {
        "canvas": {"preset": "ieee-single", "height_in": 1.5, "default_font_pt": 6.0},
        "nodes": [
            {"id": "a", "kind": "box", "x": 0.2, "y": 0.3, "w": 0.8, "h": 0.4, "text": "Tiny"},
            {"id": "oob", "kind": "box", "x": 3.1, "y": 0.3, "w": 0.8, "h": 0.4, "text": "OOB"},
        ],
        "connectors": [{"id": "c1", "from": "a", "to": "oob"}],
    }
    pps.build_schematic(spec, src)

    # Break connector target id to simulate dangling connector
    parts = pps._load_pptx_parts(src)
    root = pps.parse_xml_safe(parts["ppt/slides/slide1.xml"])
    end_cxn = root.find(".//a:endCxn", pps.NS)
    end_cxn.set("id", "9999")
    parts["ppt/slides/slide1.xml"] = pps.serialize_xml(root)
    pps._write_pptx_parts(parts, src, overwrite=True)

    rep = pps.inspect_pptx(src)
    assert rep["passed"] is False
    assert any("dangling" in e for e in rep["errors"])
    assert any("outside slide canvas" in w for w in rep["warnings"])
    assert any("small text" in w for w in rep["warnings"])


def test_numeric_bounds_reject_ooxml_out_of_range_inputs(tmp_path: Path):
    base = {
        "canvas": {"preset": "ieee-single", "height_in": 2.0},
        "nodes": [{"id": "a", "kind": "box", "x": 0.2, "y": 0.2, "w": 0.8, "h": 0.4, "text": "A"}],
    }
    # Negative, zero, sub-1pt, >4000pt font sizes and bool rejected
    for bad_pt in (-5.0, 0.0, 0.5, 4001.0, True):
        spec = json.loads(json.dumps(base))
        spec["nodes"][0]["font_pt"] = bad_pt
        with pytest.raises(ValueError, match="font_pt"):
            pps.build_schematic(spec, tmp_path / "bad_font.pptx")

    # Scaled canvas pushing effective sz above 400000 rejected
    spec_scaled = json.loads(json.dumps(base))
    spec_scaled["canvas"] = {"preset": "custom", "width_in": 10.0, "height_in": 4.0, "publication_width_mm": 10.0}
    spec_scaled["nodes"][0]["font_pt"] = 200.0  # 200 * 25.4 > 4000 pt
    with pytest.raises(ValueError, match="font_pt"):
        pps.build_schematic(spec_scaled, tmp_path / "bad_scaled_font.pptx")

    # Stroke width bounds (>1584 pt or <=0)
    for bad_w in (0.0, -1.0, 1585.0):
        spec = json.loads(json.dumps(base))
        spec["nodes"][0]["stroke_pt"] = bad_w
        with pytest.raises(ValueError, match="stroke_pt"):
            pps.build_schematic(spec, tmp_path / "bad_stroke.pptx")

    # Slide dimensions outside PowerPoint [1.0, 56.0] in
    spec_huge = json.loads(json.dumps(base))
    spec_huge["canvas"] = {"preset": "custom", "width_in": 60.0, "height_in": 2.0}
    with pytest.raises(ValueError, match="Slide dimensions"):
        pps.build_schematic(spec_huge, tmp_path / "bad_slide.pptx")

    # Format font_pt out of range rejected
    valid_pptx = tmp_path / "valid.pptx"
    pps.build_schematic(base, valid_pptx)
    with pytest.raises(ValueError, match="text.font_pt"):
        pps.format_pptx(
            valid_pptx,
            tmp_path / "fmt_bad.pptx",
            {"rules": [{"selector": {"all_on_slide": True}, "text": {"font_pt": 5000.0}}]},
        )

    # Exact asymmetric OOXML ST_Coordinate bounds [-27273042329600, 27273042316900]
    assert pps.unit_to_emu(27273042316900, "emu") == 27273042316900
    assert pps.unit_to_emu(-27273042329600, "emu") == -27273042329600
    with pytest.raises(ValueError, match="ST_Coordinate"):
        pps.unit_to_emu(27273042316901, "emu")
    with pytest.raises(ValueError, match="ST_Coordinate"):
        pps.unit_to_emu(-27273042329601, "emu")


def test_negative_direction_zero_width_zero_height_connectors_pass_xsd(tmp_path: Path):
    spec = {
        "canvas": {"preset": "ieee-single", "height_in": 2.2},
        "nodes": [
            {"id": "top_left", "kind": "box", "x": 0.2, "y": 0.2, "w": 0.7, "h": 0.4, "text": "TL"},
            {"id": "top_right", "kind": "box", "x": 2.3, "y": 0.2, "w": 0.7, "h": 0.4, "text": "TR"},
            {"id": "bot_left", "kind": "box", "x": 0.2, "y": 1.4, "w": 0.7, "h": 0.4, "text": "BL"},
            {"id": "bot_right", "kind": "box", "x": 2.3, "y": 1.4, "w": 0.7, "h": 0.4, "text": "BR"},
        ],
        "connectors": [
            # Pure horizontal right-to-left (x2 < x1, cy == 0)
            {"id": "c_h_rev", "from": "top_right", "from_side": "left", "to": "top_left", "to_side": "right"},
            # Pure vertical bottom-to-top (y2 < y1, cx == 0)
            {"id": "c_v_rev", "from": "bot_left", "from_side": "top", "to": "top_left", "to_side": "bottom"},
            # Diagonal reverse (x2 < x1 and y2 < y1)
            {"id": "c_diag_rev", "from": "bot_right", "from_side": "left", "to": "top_left", "to_side": "bottom", "style": "elbow"},
        ],
    }
    out = tmp_path / "directions.pptx"
    res = pps.build_schematic(spec, out)
    assert res["ok"] is True

    parts = pps._load_pptx_parts(out)
    root = pps.parse_xml_safe(parts["ppt/slides/slide1.xml"])
    by_name = {
        pps._node_cnvpr(node).get("name"): node
        for node, _ in pps._iter_slide_objects(root.find("p:cSld/p:spTree", pps.NS))
    }
    h_geom = pps._extract_xfrm_geometry(by_name["c_h_rev"])
    assert h_geom["flipH"] is True and h_geom["flipV"] is False and h_geom["cy"] == 0 and h_geom["cx"] > 0

    v_geom = pps._extract_xfrm_geometry(by_name["c_v_rev"])
    assert v_geom["flipV"] is True and v_geom["flipH"] is False and v_geom["cx"] == 0 and v_geom["cy"] > 0

    d_geom = pps._extract_xfrm_geometry(by_name["c_diag_rev"])
    assert d_geom["flipH"] is True and d_geom["flipV"] is True and d_geom["cx"] > 0 and d_geom["cy"] > 0

    _run_ooxml_validate(out)


def test_gradient_visibility_inherited_typography_empty_para_and_nested_groups(tmp_path: Path):
    src = tmp_path / "complex.pptx"
    pps.build_schematic(_sample_spec(), src)

    parts = pps._load_pptx_parts(src)
    root = pps.parse_xml_safe(parts["ppt/slides/slide1.xml"])
    sp_tree = root.find("p:cSld/p:spTree", pps.NS)

    # 1. Replace dac fill and stroke with gradients whose FIRST stop is alpha=0 and SECOND stop is opaque!
    for sp in sp_tree.findall("p:sp", pps.NS):
        name = pps._node_cnvpr(sp).get("name")
        if name == "dac":
            sp_pr = sp.find("p:spPr", pps.NS)
            grad_fill = ET.fromstring(
                f'<a:gradFill xmlns:a="{pps.NS_A}"><a:gsLst>'
                f'<a:gs pos="0"><a:srgbClr val="FFFFFF"><a:alpha val="0"/></a:srgbClr></a:gs>'
                f'<a:gs pos="100000"><a:srgbClr val="436D91"/></a:gs>'
                f"</a:gsLst></a:gradFill>"
            )
            pps._replace_or_insert(sp_pr, grad_fill, pps._FILL_TAGS, pps._SPPR_ORDER)
            ln = sp_pr.find("a:ln", pps.NS)
            grad_stroke = ET.fromstring(
                f'<a:gradFill xmlns:a="{pps.NS_A}"><a:gsLst>'
                f'<a:gs pos="0"><a:srgbClr val="000000"><a:alpha val="0%"/></a:srgbClr></a:gs>'
                f'<a:gs pos="100000"><a:srgbClr val="111111"><a:alpha val="100000"/></a:srgbClr></a:gs>'
                f"</a:gsLst></a:gradFill>"
            )
            pps._replace_or_insert(ln, grad_stroke, pps._FILL_TAGS, pps._LN_ORDER)

    # 2. Add a shape with:
    #    - paragraph 1: inherited body size via pPr/defRPr (6 pt -> should trigger small text warning in inspect!) + a:fld
    #    - paragraph 2: layout/theme-inherited body run (no sz anywhere) + explicit subscript run (sz=600)
    #    - paragraph 3: empty paragraph with endParaRPr sz=800
    sp_inherited = ET.fromstring(
        f'<p:sp xmlns:p="{pps.NS_P}" xmlns:a="{pps.NS_A}">'
        f'<p:nvSpPr><p:cNvPr id="50" name="inh_box"/><p:cNvSpPr/><p:nvPr/></p:nvSpPr>'
        f'<p:spPr><a:xfrm><a:off x="91440" y="91440"/><a:ext cx="914400" cy="457200"/></a:xfrm>'
        f'<a:prstGeom prst="rect"><a:avLst/></a:prstGeom><a:noFill/><a:ln><a:noFill/></a:ln></p:spPr>'
        f'<p:txBody><a:bodyPr/><a:lstStyle/>'
        f'<a:p><a:pPr><a:defRPr sz="600"><a:latin typeface="Calibri"/></a:defRPr></a:pPr>'
        f'<a:fld id="{{11111111-1111-1111-1111-111111111111}}" type="slidenum"><a:t>1</a:t></a:fld></a:p>'
        f'<a:p><a:r><a:t>Body</a:t></a:r><a:r><a:rPr sz="600" baseline="-25000"/><a:t>sub</a:t></a:r></a:p>'
        f'<a:p><a:endParaRPr lang="en-US" sz="800"/></a:p>'
        f'</p:txBody></p:sp>'
    )
    sp_tree.append(sp_inherited)

    # 3. Add a nested p:grpSp with an inner shape + a connector referencing the group
    grp = ET.fromstring(
        f'<p:grpSp xmlns:p="{pps.NS_P}" xmlns:a="{pps.NS_A}">'
        f'<p:nvGrpSpPr><p:cNvPr id="60" name="outer_grp"/><p:cNvGrpSpPr/><p:nvPr/></p:nvGrpSpPr>'
        f'<p:grpSpPr><a:xfrm><a:off x="91440" y="91440"/><a:ext cx="914400" cy="457200"/>'
        f'<a:chOff x="91440" y="91440"/><a:chExt cx="914400" cy="457200"/></a:xfrm></p:grpSpPr>'
        f'<p:grpSp><p:nvGrpSpPr><p:cNvPr id="61" name="inner_grp"/><p:cNvGrpSpPr/><p:nvPr/></p:nvGrpSpPr>'
        f'<p:grpSpPr><a:xfrm><a:off x="91440" y="91440"/><a:ext cx="457200" cy="228600"/>'
        f'<a:chOff x="91440" y="91440"/><a:chExt cx="457200" cy="228600"/></a:xfrm></p:grpSpPr>'
        f'<p:sp><p:nvSpPr><p:cNvPr id="62" name="nested_child"/><p:cNvSpPr/><p:nvPr/></p:nvSpPr>'
        f'<p:spPr><a:xfrm><a:off x="91440" y="91440"/><a:ext cx="457200" cy="228600"/></a:xfrm>'
        f'<a:prstGeom prst="rect"><a:avLst/></a:prstGeom><a:solidFill><a:srgbClr val="FFFFFF"/></a:solidFill>'
        f'<a:ln w="9525"><a:solidFill><a:srgbClr val="111111"/></a:solidFill></a:ln></p:spPr>'
        f'<p:txBody><a:bodyPr/><a:lstStyle/><a:p><a:r><a:rPr sz="850"/><a:t>Nested</a:t></a:r></a:p></p:txBody>'
        f'</p:sp></p:grpSp></p:grpSp>'
    )
    sp_tree.append(grp)
    grp_cxn = ET.fromstring(
        f'<p:cxnSp xmlns:p="{pps.NS_P}" xmlns:a="{pps.NS_A}">'
        f'<p:nvCxnSpPr><p:cNvPr id="63" name="c_to_grp"/><p:cNvCxnSpPr>'
        f'<a:stCxn id="60" idx="3"/><a:endCxn id="4" idx="2"/></p:cNvCxnSpPr><p:nvPr/></p:nvCxnSpPr>'
        f'<p:spPr><a:xfrm><a:off x="1005840" y="320040"/><a:ext cx="137160" cy="192024"/></a:xfrm>'
        f'<a:prstGeom prst="straightConnector1"><a:avLst/></a:prstGeom>'
        f'<a:ln w="9525"><a:solidFill><a:srgbClr val="111111"/></a:solidFill></a:ln></p:spPr></p:cxnSp>'
    )
    sp_tree.append(grp_cxn)

    parts["ppt/slides/slide1.xml"] = pps.serialize_xml(root)
    pps._write_pptx_parts(parts, src, overwrite=True)

    # Check inspect catches: defRPr 6pt field, unresolved inherited body run, and group connector warning
    rep = pps.inspect_pptx(src)
    typo = rep["slides"][0]["typography"]
    assert "Calibri" in typo["fonts"]
    assert typo["unresolved_inherited_size_runs"] == 1
    assert any("small text (6.00 pt" in w for w in rep["warnings"])
    assert any("inherit font size from slide layout/master/theme" in w for w in rep["warnings"])
    assert any("attaches to a grouped shape" in w for w in rep["warnings"])

    # Check gradient visibility -> dac must be visible and updated by format!
    dst1 = tmp_path / "fmt_no_groups.pptx"
    rec1 = pps.format_pptx(
        src,
        dst1,
        {
            "rules": [
                {
                    "slides": [1],
                    "selector": {"names": ["dac", "inh_box", "nested_child"]},
                    "text": {"font_family": "Times New Roman", "font_pt": 9.0},
                    "stroke": {"width_pt": 1.2},
                    "fill": {"color": "#DDEEFF"},
                }
            ]
        },
    )
    assert rec1["geometry_invariance_verified"] is True
    changed_names1 = {c["name"] for c in rec1["changes"]}
    assert "dac" in changed_names1
    assert "inh_box" in changed_names1
    assert "nested_child" not in changed_names1  # Skipped because include_grouped defaults to False
    assert any("kept original sz" in w for w in rec1["warnings"])
    inh_change = next(c for c in rec1["changes"] if c["name"] == "inh_box")
    assert inh_change["applied"]["text_runs"] > 0
    assert inh_change["applied"]["end_para_rpr"] == 1

    after_root1 = pps.parse_xml_safe(pps._load_pptx_parts(dst1)["ppt/slides/slide1.xml"])
    by_name1 = {
        pps._node_cnvpr(n).get("name"): n
        for n, _ in pps._iter_slide_objects(after_root1.find("p:cSld/p:spTree", pps.NS))
    }
    # Gradient fill & stroke on dac were treated as visible and updated
    assert by_name1["dac"].find("p:spPr/a:solidFill/a:srgbClr", pps.NS).get("val") == "DDEEFF"
    assert by_name1["dac"].find("p:spPr/a:ln", pps.NS).get("w") == str(round(1.2 * pps.EMU_PER_PT))
    # Empty paragraph endParaRPr in inh_box WAS updated to sz=900
    inh_paras = by_name1["inh_box"].findall("p:txBody/a:p", pps.NS)
    assert inh_paras[2].find("a:endParaRPr", pps.NS).get("sz") == "900"
    # Baseline subscript with unknown inherited body kept original sz=600
    assert inh_paras[1].findall("a:r", pps.NS)[1].find("a:rPr", pps.NS).get("sz") == "600"

    # Now enable include_grouped=True and confirm nested_child IS formatted with exact group geometry invariance
    dst2 = tmp_path / "fmt_with_groups.pptx"
    rec2 = pps.format_pptx(
        src,
        dst2,
        {
            "rules": [
                {
                    "slides": [1],
                    "selector": {"names": ["nested_child"], "include_grouped": True},
                    "text": {"font_pt": 10.0},
                }
            ]
        },
    )
    assert rec2["geometry_invariance_verified"] is True
    assert {c["name"] for c in rec2["changes"]} == {"nested_child"}
    _run_ooxml_validate(dst1)
    _run_ooxml_validate(dst2)


def test_multislide_presentation_order_targeting(tmp_path: Path):
    # Build a 2-slide PPTX and swap p:sldIdLst order so displayed slide 1 is slide2.xml and slide 2 is slide1.xml
    prs = Presentation()
    s1 = prs.slides.add_slide(prs.slide_layouts[6])
    tb1 = s1.shapes.add_textbox(pps.Emu(91440), pps.Emu(91440), pps.Emu(914400), pps.Emu(457200))
    tb1.name = "box_s1"
    tb1.text_frame.paragraphs[0].add_run().text = "FirstStorage"
    s2 = prs.slides.add_slide(prs.slide_layouts[6])
    tb2 = s2.shapes.add_textbox(pps.Emu(91440), pps.Emu(91440), pps.Emu(914400), pps.Emu(457200))
    tb2.name = "box_s2"
    tb2.text_frame.paragraphs[0].add_run().text = "SecondStorage"
    src = tmp_path / "multi.pptx"
    prs.save(str(src))

    parts = pps._load_pptx_parts(src)
    pres_root = pps.parse_xml_safe(parts["ppt/presentation.xml"])
    sld_lst = pres_root.find("p:sldIdLst", pps.NS)
    children = list(sld_lst)
    sld_lst.remove(children[1])
    sld_lst.insert(0, children[1])
    parts["ppt/presentation.xml"] = pps.serialize_xml(pres_root)
    pps._write_pptx_parts(parts, src, overwrite=True)

    # Target displayed slide [1] -> must modify ppt/slides/slide2.xml, NOT slide1.xml!
    dst = tmp_path / "multi_fmt.pptx"
    rec = pps.format_pptx(
        src,
        dst,
        {"rules": [{"slides": [1], "selector": {"all_on_slide": True}, "text": {"font_family": "Times New Roman", "font_pt": 9.5}}]},
    )
    assert rec["modified_parts"] == ["ppt/slides/slide2.xml"]
    assert {c["name"] for c in rec["changes"]} == {"box_s2"}
    assert rec["geometry_invariance_verified"] is True
    _run_ooxml_validate(dst)


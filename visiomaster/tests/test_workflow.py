from __future__ import annotations

import importlib.util
import json
import shutil
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from PIL import Image, ImageDraw

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("visiomaster_workflow", ROOT / "scripts" / "visio_workflow.py")
workflow = importlib.util.module_from_spec(SPEC)
assert SPEC.loader is not None
SPEC.loader.exec_module(workflow)


@pytest.mark.parametrize("script", ["visio_workflow.py", "visio_edit.py"])
def test_cli_keeps_local_and_vendor_modules_free_of_bytecode(tmp_path: Path, script: str) -> None:
    for folder in ("scripts", "vendor/upstream/scripts", "vendor/vsdx/vsdx"):
        shutil.copytree(ROOT / folder, tmp_path / folder, ignore=shutil.ignore_patterns("__pycache__"))
    subprocess.run([sys.executable, "-E", "-X", "utf8", str(tmp_path / "scripts" / script), "--help"],
                   check=True, capture_output=True)
    assert not list(tmp_path.rglob("__pycache__"))


def test_templates_pass_scene_and_font_preflight() -> None:
    for path in (ROOT / "templates").glob("*.scene.json"):
        workflow.check_scene(path)


def test_scene_diff_tracks_named_objects_and_page() -> None:
    before = {"nodes": [{"id": "module", "text": "M"}], "edges": [{"id": "edge", "from": "module"}], "page": {}}
    after = {"nodes": [{"id": "module", "text": "Module"}], "edges": [{"id": "edge", "from": "module"}], "page": {"width": 10}}
    changes = workflow.scene_changes(before, after)
    assert set(changes["objects"]) == {"nodes:module"}
    assert changes["page_changed"]


def test_scene_diff_reports_added_and_removed_ids() -> None:
    before = {"nodes": [{"id": "old", "text": "A"}], "edges": []}
    after = {"nodes": [{"id": "new", "text": "B"}], "edges": []}
    changes = workflow.scene_changes(before, after)
    assert set(changes["objects"]) == {"nodes:new", "nodes:old"}


def test_pending_questions_are_read_from_scene_metadata() -> None:
    template = json.loads((ROOT / "templates" / "system-architecture.scene.json").read_text(encoding="utf-8"))
    template["metadata"]["pending_questions"] = ["Which direction is confirmed?"]
    assert template["metadata"]["pending_questions"]


def test_cjk_font_uses_asian_font_cell_without_touching_underline(monkeypatch) -> None:
    class Cell:
        FormulaU = ""

    class Shape:
        Text = "中文标签"
        Shapes = SimpleNamespace(Count=0)

        def __init__(self) -> None:
            self.cells = {}

        def RowCount(self, section: int) -> int:
            assert section == workflow.VIS_SECTION_CHARACTER
            return 1

        def CellsSRC(self, section: int, row: int, column: int) -> Cell:
            key = (section, row, column)
            return self.cells.setdefault(key, Cell())

    monkeypatch.setattr(
        workflow, "font_resolution_for_style",
        lambda style, text: SimpleNamespace(resolved="SimSun"),
    )
    shape = Shape()

    workflow.fix_cjk_font(shape, {}, shape.Text)

    assert shape.cells[(3, 0, workflow.VIS_CHARACTER_FONT)].FormulaU == 'FONT("SimSun")'
    assert shape.cells[(3, 0, workflow.VIS_CHARACTER_ASIAN_FONT)].FormulaU == 'FONT("SimSun")'
    assert (3, 0, 8) not in shape.cells
    assert workflow.character_font_rows(shape) == [
        {"row": 0, "font": 'FONT("SimSun")', "asian_font": 'FONT("SimSun")'}
    ]
    monkeypatch.setattr(workflow, "font_resolution_for_style",
                        lambda *_: SimpleNamespace(resolved="Times New Roman"))
    shape.Text = "≥"
    style = {"font_family": "Times New Roman"}
    workflow.fix_cjk_font(shape, style, shape.Text, formula_fragment=True)
    assert shape.cells[(3, 0, 51)].FormulaU == 'FONT("Times New Roman")'
    shape.cells.clear()
    workflow.fix_cjk_font(shape, style, "P", formula_fragment=True)
    assert not shape.cells


def test_font_size_fallback_requires_only_font_size_and_visible_pixels(tmp_path: Path) -> None:
    before = {
        "version": "0.1",
        "metadata": {},
        "page": {"width": 4, "height": 2},
        "nodes": [{"id": "label", "type": "text_block", "text": "标签", "style": {"font_size_pt": 16, "font_family": "SimSun"}}],
        "edges": [],
        "assets": [],
    }
    after = json.loads(json.dumps(before, ensure_ascii=False))
    after["nodes"][0]["style"]["font_size_pt"] = 18
    before_png = tmp_path / "before.png"
    after_png = tmp_path / "after.png"
    for path, width in ((before_png, 1), (after_png, 2)):
        image = Image.new("RGB", (8, 8), "white")
        ImageDraw.Draw(image).rectangle((0, 0, width - 1, 1), fill="black")
        image.save(path)

    accepted = workflow.font_size_noop_fallback(
        before,
        after,
        [workflow.UPSTREAM_UNKNOWN_EFFECTIVE_FIELD],
        before_png,
        after_png,
    )
    assert accepted is not None
    assert accepted["changed_ids"] == ["label"]

    after["nodes"][0]["text"] = "其他标签"
    assert workflow.only_node_font_size_changes(before, after) == []

    after["nodes"][0]["text"] = "标签"
    same_image = Image.new("RGB", (8, 8), "white")
    ImageDraw.Draw(same_image).rectangle((0, 0, 0, 1), fill="black")
    same_image.save(after_png)
    assert workflow.font_size_noop_fallback(
        before,
        after,
        [workflow.UPSTREAM_UNKNOWN_EFFECTIVE_FIELD],
        after_png,
        after_png,
    ) is None


def style_pair(tmp_path, field, *, extra=0, stray=False, unchanged=False):
    italic = field == "font_italic"
    args = SimpleNamespace(allow_id=["part"], allow_page=False, report=tmp_path / "diff.json")
    for side, second in (("before", False), ("after", True)):
        value = second if italic else (3 if second else 1)
        node = dict(id="part", type="text_block" if italic else "process_box",
                    text="P" if italic else "", style={field: value},
                    x=4/72, y=4/72, w=20/72, h=20/72)
        scene = tmp_path / (side + ".scene.json")
        workflow.write_report(scene, {"page": {"height": 28/72, "width": 52/72, "units": "in"},
                                      "nodes": [node], "edges": []})
        png = tmp_path / (side + ".png")
        setattr(args, side + "_scene", str(scene))
        setattr(args, side + "_png", str(png))
        grow = int(second and not italic and not unchanged)
        dx = grow + (extra if second else 0)
        image = Image.new("RGB", (51 + dx, 25 + 2*grow), "white")
        pen = ImageDraw.Draw(image)
        pen.rectangle((2, 2, 22 + 2*grow, 22 + 2*grow), outline="black", width=1 + 2*grow)
        pen.rectangle((34+dx, 3+grow, 48+dx, 21+grow), outline="black")
        pen.line((10+dx, 17+grow, 10+dx+int(italic and second and not unchanged)*3, 7+grow), fill="black")
        if second and stray:
            pen.rectangle((38+dx, 10, 42+dx, 13), fill="black")
        image.save(png, dpi=(72, 72))
        workflow.write_report(png.with_suffix(".render.json"), {
            "status": "rendered_pending_visual_review", "scene_sha256": workflow.sha256(scene),
            "outputs": {"png": {"sha256": workflow.sha256(png)}},
            "export_padding": {"dpi": 72, "padding_px": 2, "scaled_objects": False,
                               "size_px": list(image.size), "translation_in": [(dx-2)/72, (grow+1)/72]},
        })
    return args


@pytest.mark.parametrize("field", ["font_italic", "line_weight_pt"])
def test_compare_local_style(tmp_path, field):
    args = style_pair(tmp_path, field)
    workflow.compare(args)
    assert workflow.read_json(args.report)["style_fallback"]["field"] == field
    args.allow_id = ["different"]
    with pytest.raises(ValueError, match="outside requested"):
        workflow.compare(args)
    args.allow_id = ["part"]
    changed = workflow.read_json(args.after_scene)
    changed["nodes"][0]["style"]["unknown_test"] = True
    workflow.write_report(args.after_scene, changed)
    with pytest.raises(ValueError, match="ROUND NO-OP GATE FAILED|No recognized effective change"):
        workflow.compare(args)


@pytest.mark.parametrize("field,options", [
    ("font_italic", {"unchanged": True}), ("font_italic", {"stray": True}),
    ("line_weight_pt", {"unchanged": True}), ("line_weight_pt", {"stray": True}),
    ("line_weight_pt", {"extra": 4}),
])
def test_compare_rejects_unexplained_pixels(tmp_path, field, options):
    with pytest.raises(ValueError, match="ROUND NO-OP GATE FAILED"):
        workflow.compare(style_pair(tmp_path, field, **options))


def test_style_check_rejects_stale_report_and_mismatched_resolution(tmp_path):
    args = style_pair(tmp_path, "line_weight_pt")
    report = Path(args.after_png).with_suffix(".render.json")
    data = workflow.read_json(report)
    data["export_padding"]["dpi"] = 144
    workflow.write_report(report, data)
    with pytest.raises(ValueError, match="ROUND NO-OP GATE FAILED"):
        workflow.compare(args)
    data["scene_sha256"] = "stale"
    workflow.write_report(report, data)
    with pytest.raises(ValueError, match="does not match"):
        workflow.compare(args)

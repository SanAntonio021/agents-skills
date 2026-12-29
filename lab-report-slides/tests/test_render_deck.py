import json
import sys
import tempfile
import unittest
import zipfile
import xml.etree.ElementTree as ET
import shutil
from unittest.mock import patch
from types import SimpleNamespace
from pathlib import Path

from PIL import Image
from pptx import Presentation
from pptx.enum.shapes import MSO_SHAPE

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import render_deck  # noqa: E402


class RenderDeckTests(unittest.TestCase):
    @staticmethod
    def grouped(counts, length=32, start=1):
        groups = [{"title": f"组{n}", "items": [{"lead": "验证", "text": "文" * length}
                                                for _ in range(count)]} for n, count in enumerate(counts, 1)]
        return {"type": "overview", "title": "工作总览", "overview_groups": groups, "overview_start_index": start}

    def test_grouped_overview_order_continuation_and_conflicts(self):
        slide = self.grouped([1, 2, 3])
        deck = {"allow_text_only": True, "slides": [slide, self.grouped([1], start=7)]}
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "groups.pptx"
            render_deck.make_pptx(deck, render_deck.validate_deck(deck, path.parent), path)
            pages = Presentation(path).slides
            banners = [s for s in pages[0].shapes if s.has_text_frame and s.text.startswith("组")]
            self.assertEqual([b.text for b in banners], ["组1", "组2", "组3"])
            self.assertTrue(all(b.auto_shape_type == MSO_SHAPE.ROUNDED_RECTANGLE for b in banners))
            self.assertEqual([round(b.left.inches, 2) for b in banners], [0.40, 0.40, 6.83])
            self.assertEqual(len({str(b.fill.fore_color.rgb) for b in banners}), 3)
            item_boxes = [s for s in pages[0].shapes if s.has_text_frame and s.text and s.text[0].isdigit()]
            self.assertEqual([round(b.left.inches, 2) for b in item_boxes], [0.40, 0.40, 6.83])
            self.assertTrue(item_boxes[0].text.startswith("1  验证"))
            self.assertTrue(item_boxes[1].text.startswith("2  验证"))
            self.assertTrue(item_boxes[2].text.startswith("4  验证"))
            self.assertTrue(item_boxes[2].text.splitlines()[-2].startswith("6  "))
            self.assertGreater(banners[1].top, item_boxes[0].top + item_boxes[0].height)
            self.assertEqual(item_boxes[0].text_frame.paragraphs[1]._p.pPr.get("marL"), "256032")
            self.assertEqual(item_boxes[2].text_frame.paragraphs[-1].space_after.pt, 0)
            rest_banners = [s for s in pages[1].shapes if s.has_text_frame and s.text.startswith("组")]
            rest_items = [s for s in pages[1].shapes if s.has_text_frame and s.text and s.text[0].isdigit()]
            self.assertEqual(len(rest_banners), 1)
            self.assertEqual(rest_banners[0].auto_shape_type, MSO_SHAPE.ROUNDED_RECTANGLE)
            self.assertAlmostEqual(rest_banners[0].left.inches, 0.40)
            self.assertEqual(len(rest_items), 1)
            self.assertAlmostEqual(rest_items[0].left.inches, 0.40)
            self.assertIn("7  验证", rest_items[0].text)
        invalid = [self.grouped([]), self.grouped([1]), self.grouped([0, 1]), dict(slide, type="result")]
        invalid += [dict(slide, overview_start_index=v) for v in (False, True, 0, -1, 1.5, "3")]
        invalid += [dict(slide, **{key: "x"}) for key in (
            "body", "blocks", "overview_items", "columns", "archetype", "summary", "subtitle", "project", "section", "kicker")]
        for key in ("title", "lead", "text"):
            for value in [" ", "a\nb", "a\u2028b", None] + (["字" * 30] if key != "text" else []):
                bad = self.grouped([1, 1])
                group = bad["overview_groups"][0]
                (group if key == "title" else group["items"][0])[key] = value
                invalid.append(bad)
        for bad in invalid:
            with self.subTest(bad=bad), self.assertRaises(render_deck.DeckValidationError) as ctx:
                render_deck.validate_deck({"allow_text_only": True, "slides": [bad]}, Path.cwd())
            self.assertEqual(ctx.exception.rule, "overview_groups")
        for extra, rule in [({}, "deck_missing_visuals"), ({"template_spec": "local.json"}, "template_unsupported_field")]:
            with self.assertRaises(render_deck.DeckValidationError) as ctx:
                render_deck.validate_deck({"slides": [slide], **extra}, Path.cwd())
            self.assertEqual(ctx.exception.rule, rule)

    def test_grouped_overview_shared_font_and_capacity(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            deck = {"allow_text_only": True, "slides": [self.grouped([3, 3]), self.grouped([2, 3, 4], 48)]}
            path = root / "sizes.pptx"
            render_deck.make_pptx(deck, render_deck.validate_deck(deck, root), path, strict_density=True)
            for page, size in zip(Presentation(path).slides, [16, 14]):
                banners = [s for s in page.shapes if s.has_text_frame and s.text.startswith("组")]
                item_boxes = [s for s in page.shapes if s.has_text_frame and s.text and s.text[0].isdigit()]
                self.assertEqual(len(banners), len(item_boxes))
                self.assertEqual({round(b.left.inches, 2) for b in banners}, {0.40, 6.83})
                for banner in banners:
                    self.assertEqual(banner.auto_shape_type, MSO_SHAPE.ROUNDED_RECTANGLE)
                    run = banner.text_frame.paragraphs[0].runs[0]
                    self.assertTrue(run.font.bold)
                    self.assertEqual(run.font.size.pt, 18)
                for box in item_boxes:
                    runs = [p.runs[0] for p in box.text_frame.paragraphs]
                    self.assertEqual({r.font.size.pt for r in runs if not r.font.bold}, {size})
                    self.assertEqual({r.font.size.pt for r in runs if r.font.bold}, {16})
            src = root / "check.json"
            for slide, rule in [(self.grouped([6, 2]), "overview_overflow"),
                                (self.grouped([1, 1], 61), "overview_item_length")]:
                src.write_text(json.dumps({"allow_text_only": True, "slides": [slide]}), encoding="utf-8")
                result = render_deck.validate_deck_cli(src, daily_report=True)
                self.assertEqual(result["errors"][0]["rule"], rule)
                if rule == "overview_overflow":
                    self.assertIn("左栏 组1", result["errors"][0]["message"])
                else:
                    self.assertTrue(render_deck.validate_deck_cli(src)["ok"])

    def test_body_length_follows_geometry_in_daily_and_strict_modes_only(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            path = root / "detail.json"
            Image.new("RGB", (200, 160)).save(root / "figure.png")
            img = {"type": "image", "path": "figure.png"}
            table = {"type": "table", "headers": ["甲", "乙"], "rows": [["1", "2"]]}
            for layout, blocks, counts in [("figure", [img], [56]), ("figure", [img], [50, 51]),
                                           ("dual-figure", [img, img], [38, 38]), ("table", [table], [26, 25]),
                                           ("two-column", [], [56])]:
                with self.subTest(layout=layout, counts=counts):
                    slide = {"title": "对比", "archetype": layout, "blocks": blocks}
                    if layout == "two-column":
                        slide["columns"] = [{"heading": h, "points": ["文" * counts[0]]} for h in "甲乙"]
                    else:
                        slide["blocks"] = blocks + [{"type": "text", "text": "文" * n} for n in counts]
                    deck = {"slides": [slide]}
                    path.write_text(json.dumps(deck), encoding="utf-8")
                    self.assertTrue(render_deck.validate_deck_cli(path)["ok"])
                    self.assertEqual(render_deck.validate_deck_cli(path, daily_report=True)["errors"][0]["rule"], "body_length")
                    deck["strict_density"] = True
                    path.write_text(json.dumps(deck), encoding="utf-8")
                    self.assertEqual(render_deck.validate_deck_cli(path)["errors"][0]["rule"], "body_length")
                    with self.assertRaises(render_deck.DeckValidationError) as ctx:
                        render_deck.make_pptx(deck, render_deck.validate_deck(deck, root), root / "bad.pptx")
                    self.assertEqual(ctx.exception.rule, "body_length")
            slide = {"archetype": "dual-figure", "blocks": [img, img, {"type": "text", "text": "文" * 300}]}
            path.write_text(json.dumps({"slides": [slide]}), encoding="utf-8")
            self.assertEqual(render_deck.validate_deck_cli(path, daily_report=True)["errors"][0]["rule"], "body_overflow")

    def test_chinese_run_order_language_and_paragraph_breaks(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "xml.pptx"
            deck = {"slides": [self.grouped([1, 1]), {"project": "项目", "title": "比较", "summary": "结果",
                    "archetype": "table", "blocks": [{"type": "table", "headers": ["甲", "乙"], "rows": [["1", "2"]]}]}]}
            render_deck.make_pptx(deck, render_deck.validate_deck(deck, path.parent), path)
            a = "{http://schemas.openxmlformats.org/drawingml/2006/main}"
            with zipfile.ZipFile(path) as archive:
                for n in (1, 2):
                    root = ET.fromstring(archive.read(f"ppt/slides/slide{n}.xml"))
                    paragraphs = [p for p in root.iter(a + "p") if p.find(a + "r") is not None]
                    self.assertGreater(len(paragraphs), 4)
                    for p in paragraphs:
                        props = p.find(a + "pPr")
                        self.assertEqual((props.get("eaLnBrk"), props.get("hangingPunct")), ("1", "1"))
                        for run in p.findall(a + "r"):
                            rpr = run.find(a + "rPr")
                            self.assertEqual((rpr.get("lang"), rpr.get("altLang")), ("zh-CN", "en-US"))
                            self.assertEqual([x.tag for x in rpr], [a + t for t in ("solidFill", "latin", "ea", "cs")])
                            self.assertEqual({x.get("typeface") for x in list(rpr)[1:]}, {"微软雅黑"})

    def test_unit_spacing_in_text_and_table_before_chinese(self):
        value = "100 Gb/s、97 ps、100 MHz带宽、35 ms以内、12.5/25.0 s、2 WXYZ、3 V2"
        expected = "100\u00a0Gb/s、97\u00a0ps、100\u00a0MHz带宽、35\u00a0ms以内、12.5/25.0 s、2 WXYZ、3 V2"
        self.assertEqual(render_deck._normalize_table_cell_text(value), expected)
        prs = Presentation()
        page = prs.slides.add_slide(prs.slide_layouts[6])
        box = render_deck.add_text(page, [(value, False)], 0, 0, 12, 1)
        self.assertEqual(box.text, expected)
        render_deck.add_table(page, {"headers": ["项目", "设置"], "rows": [["测试", value]]}, (0, 1, 12, 4), "微软雅黑")
        self.assertEqual(page.shapes[-1].table.cell(1, 1).text, expected)

    def test_overview_preserves_full_text_with_mixed_weight_and_item_spacing(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            deck = {"allow_text_only": True, "slides": [{
                "type": "overview", "title": "今日工作总览", "overview_items": [
                    {"lead": "架构比较", "text": "比较两种架构，测量时刻为12:30。"},
                    {"lead": "论文已提交"}]},
                {"title": "普通页", "body": "1. 说明：保持普通正文。\n2. 另一项"}]}
            path = root / "overview.pptx"
            render_deck.make_pptx(deck, render_deck.validate_deck(deck, root), path)
            prs = Presentation(path)
            body = next(s for s in prs.slides[0].shapes if s.has_text_frame and s.text.startswith("1. 架构比较"))
            paragraphs = body.text_frame.paragraphs
            self.assertEqual(body.text, "1. 架构比较：比较两种架构，测量时刻为12:30。\n2. 论文已提交")
            self.assertEqual([(r.text, r.font.bold) for r in paragraphs[0].runs],
                             [("1. 架构比较：", True), ("比较两种架构，测量时刻为12:30。", False)])
            self.assertTrue(paragraphs[1].runs[0].font.bold)
            self.assertEqual([p.space_after.pt for p in paragraphs], [18, 0])
            self.assertTrue(all(p.line_spacing == 1.15 for p in paragraphs))
            self.assertTrue(all(r.font.size.pt == 22 for p in paragraphs for r in p.runs))
            normal = next(s for s in prs.slides[1].shapes if s.has_text_frame and s.text.startswith("1. 说明"))
            self.assertFalse(normal.text_frame.paragraphs[0].runs[0].font.bold)
            self.assertEqual(normal.text_frame.paragraphs[0].space_after.pt, 8)

    def test_legacy_overview_and_invalid_structured_items(self):
        slide = {"type": "overview", "blocks": [{"type": "text", "text": "1. 短句：说明\n2. 没有分界\n3. 采集时刻12:30"}]}
        self.assertEqual(render_deck.slide_text_rows(slide)[1], ["1. 短句：", "", ""])
        invalid = [[], [{"lead": ""}], [{"lead": "短句\n第二段"}], [{"lead": "短句", "text": None}]]
        for items in invalid:
            with self.subTest(items=items), self.assertRaises(ValueError):
                render_deck.validate_deck({"allow_text_only": True, "slides": [
                    {"type": "overview", "overview_items": items}]}, Path.cwd())
        with self.assertRaisesRegex(ValueError, "without blocks or body"):
            render_deck.validate_deck({"allow_text_only": True, "slides": [
                {"type": "overview", "body": "已有正文", "overview_items": [{"lead": "短句"}]}]}, Path.cwd())

    def test_overview_continuation_uses_same_font_and_spacing(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            deck = {"allow_text_only": True, "slides": [
                {"type": "overview", "title": "今日工作总览", "font_sizes": {"body": 22},
                 "overview_items": [{"lead": "第一项", "text": "说明一"}]},
                {"type": "overview", "title": "今日工作总览（续）", "font_sizes": {"body": 22},
                 "overview_items": [{"lead": "第二项", "text": "说明二"}]}]}
            path = root / "overview_continuation.pptx"
            render_deck.make_pptx(deck, render_deck.validate_deck(deck, root), path)
            prs = Presentation(path)
            self.assertEqual(len(prs.slides), 2)
            for slide in prs.slides:
                body = next(sh for sh in slide.shapes if sh.has_text_frame and sh.text_frame.text.startswith("1."))
                self.assertEqual(body.text_frame.paragraphs[0].runs[0].font.size.pt, 22)

    def test_overview_does_not_reduce_font_or_spacing_when_crowded(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            deck = {"allow_text_only": True, "slides": [{"type": "overview",
                "overview_items": [{"lead": "短句", "text": "解释"} for _ in range(10)]}]}
            with self.assertRaisesRegex(ValueError, "Overview text does not fit"):
                render_deck.make_pptx(deck, render_deck.validate_deck(deck, root), root / "crowded.pptx")

    def test_project_title_keeps_distinct_native_runs_and_three_spaces(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            deck = {"allow_text_only": True, "slides": [{
                "project": "多流项目", "title": "采集窗口对比", "font_sizes": {"title": 36},
                "body": "完成三组模拟波形的离线对比。"}, {
                "type": "next_steps", "project": "ignored", "title": "下一步工作",
                "next_steps": ["开展实测"]}]}
            path = root / "title-test.pptx"
            render_deck.make_pptx(deck, render_deck.validate_deck(deck, root), path)
            prs = Presentation(path)
            title = next(s for s in prs.slides[0].shapes if s.has_text_frame and s.text == "多流项目   采集窗口对比")
            paragraph = title.text_frame.paragraphs[0]
            self.assertEqual(len(title.text_frame.paragraphs), 1)
            self.assertEqual([(r.text, r.font.size.pt, r.font.bold) for r in paragraph.runs],
                             [("多流项目", 36, True), ("   采集窗口对比", 28, False)])
            self.assertFalse(title.text_frame.word_wrap)
            self.assertFalse(any(s.has_text_frame and "ignored" in s.text for s in prs.slides[1].shapes))

    def test_project_title_size_uses_two_stops_and_rejects_multiline_labels(self):
        for size, expected in [(36, 28), (44, 36), (24, 20), (31, 26)]:
            self.assertEqual(render_deck.topic_font_size(size), expected)
        with self.assertRaises(ValueError):
            render_deck.topic_font_size(14)
        for project, title in [("", "Topic"), ("A\nB", "Topic"), ("Project", "A\tB")]:
            with self.assertRaises(ValueError):
                render_deck.project_title({"project": project, "title": title})

    def test_native_manifest_rejects_inputs_changed_during_export(self):
        for changed in ('template', 'spec'):
            with self.subTest(changed=changed), tempfile.TemporaryDirectory() as temp:
                root = Path(temp)
                source = root / 'template.pptx'
                source.write_bytes(b'original fixture')
                spec = root / 'template-spec.json'
                spec.write_text(json.dumps({'template_path': str(source)}), encoding='utf-8')
                def make(deck, slides, path, **kwargs):
                    presentation = Presentation()
                    presentation.slides.add_slide(presentation.slide_layouts[6])
                    presentation.save(path)
                    return []
                def export(pptx, pdf, pages, **kwargs):
                    pdf.write_bytes(b'mock PDF')
                    for page in pages:
                        Image.new('RGB', (1600, 900), 'white').save(page)
                    target = source if changed == 'template' else spec
                    target.write_bytes(b'changed while exporting')
                with patch.object(render_deck, 'make_pptx', side_effect=make), patch.object(render_deck, 'export_pptx', side_effect=export):
                    with self.assertRaisesRegex(render_deck.RenderFailure, 'changed during report rendering'):
                        render_deck.render_outputs({'template_spec': str(spec)}, [{'title': 'Test'}], root / 'deck.json', root, 'report', 'report', pdf_render=True)
                manifest = json.loads((root / 'report.manifest.json').read_text(encoding='utf-8'))
                self.assertEqual(manifest['stages']['structure'], 'failed')
                self.assertFalse(manifest['ok'])

    def test_non_widescreen_preview_preserves_aspect_ratio(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            presentation = Presentation()
            presentation.slide_width = 9144000
            presentation.slide_height = 6858000
            presentation.slides.add_slide(presentation.slide_layouts[6])
            pptx = root / 'four-by-three.pptx'
            presentation.save(pptx)
            runner = root / 'runner.py'
            runner.write_text('# mock', encoding='utf-8')
            poppler = root / 'fake-pdftoppm.exe'
            poppler.touch()
            def run(command, **kwargs):
                if command[0] == str(poppler):
                    self.assertEqual(command[command.index('-scale-to-y') + 1], '1200')
                    Image.new('RGB', (1600, 1200), 'white').save(command[-1] + '-1.png')
                else:
                    (root / 'out.pdf').write_bytes(b'mock PDF')
                return SimpleNamespace(returncode=0, stdout='{"ok": true}')
            with patch.dict('os.environ', {'LAB_REPORT_LO_RUNNER': str(runner), 'LAB_REPORT_PDFTOPPM': str(poppler)}), patch.object(render_deck.subprocess, 'run', side_effect=run):
                render_deck.export_pptx(pptx, root / 'out.pdf', [root / 'out.png'])
            with Image.open(root / 'out.png') as rendered:
                self.assertEqual(rendered.size, (1600, 1200))

    def test_missing_explicit_runner_does_not_fall_back(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            with patch.dict('os.environ', {'LAB_REPORT_LO_RUNNER': str(root / 'missing.py')}):
                with self.assertRaisesRegex(ValueError, 'LAB_REPORT_LO_RUNNER'):
                    render_deck.export_pptx(root / 'in.pptx', root / 'out.pdf', [])

    def test_custom_office_path_is_forwarded_and_bad_runner_json_is_clear(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            runner = root / 'runner.py'
            runner.write_text('# fake test entry', encoding='utf-8')
            custom_office = str(root / 'custom office' / 'soffice.com')
            Path(custom_office).parent.mkdir()
            Path(custom_office).touch()
            with patch.dict('os.environ', {'LAB_REPORT_LO_RUNNER': str(runner), 'LAB_REPORT_SOFFICE': custom_office}):
                with patch.object(render_deck.subprocess, 'run', return_value=SimpleNamespace(stdout='not JSON', returncode=1)) as run:
                    with self.assertRaisesRegex(RuntimeError, 'check_dependencies.py'):
                        render_deck.export_pptx(root / 'in.pptx', root / 'out.pdf', [])
                    self.assertEqual(run.call_args.args[0][-2:], ['--soffice', custom_office])

    def test_exports_actual_pptx_renders_and_preserves_editable_objects(self):
        with tempfile.TemporaryDirectory() as temp:
            base = Path(temp)
            image = base / "result.png"
            Image.new("RGB", (320, 180), "#4472C4").save(image)
            deck = base / "deck.json"
            deck.write_text(json.dumps({
                "title": "测试汇报",
                "date": "20260715",
                "slides": [{"title": "测试结果", "status": "已完成", "blocks": [{"type": "text", "text": "完成测试"}, {"type": "image", "path": str(image), "caption": "结果图"}]}]
            }, ensure_ascii=False), encoding="utf-8")
            output = base / "out"
            with patch.object(render_deck, "export_pptx", side_effect=AssertionError("daily generation must not render")):
                manifest = render_deck.render(deck, output, "20260715", daily_report=True)

            self.assertEqual(manifest["slide_count"], 1)
            self.assertFalse((output / "20260715.html").exists())
            self.assertFalse(manifest["html_preview"])
            self.assertFalse(manifest["pdf_render"])
            self.assertNotIn("html", manifest["files"])
            self.assertNotIn("pdf", manifest["files"])
            self.assertNotIn("png", manifest["files"])
            self.assertFalse((output / "20260715.pdf").exists())
            self.assertTrue(zipfile.is_zipfile(output / "20260715.pptx"))
            presentation = Presentation(output / "20260715.pptx")
            slide = presentation.slides[0]
            self.assertTrue(any(shape.has_text_frame and "完成测试" in shape.text for shape in slide.shapes))
            pictures = [shape for shape in slide.shapes if shape.shape_type == 13]
            self.assertEqual(1, len(pictures))
            self.assertLess(pictures[0].height, presentation.slide_height * 0.8)
            self.assertEqual(manifest["render_source"], "pptx")
            self.assertEqual(manifest["status"], "native_pending")
            self.assertEqual(manifest["stages"]["structure"], "passed")
            self.assertTrue(manifest["editable_text"])
            self.assertEqual(manifest["assets"][0]["path"], str(image.resolve()))
            def export(pptx, pdf, pages, **kwargs):
                pdf.write_bytes(b"temporary PDF")
                for page in pages:
                    Image.new("RGB", (1600, 900), "white").save(page)
                kwargs["stage_callback"]("libreoffice", "passed", {})
                kwargs["stage_callback"]("png", "passed", {})
            with patch.object(render_deck, "export_pptx", side_effect=export):
                second = render_deck.render(deck, output, "20260715", daily_report=True, html_preview=True)
            self.assertEqual(second["stem"], "20260715_v2")
            self.assertTrue((output / "20260715_v2.pptx").exists())
            self.assertTrue((output / "20260715_v2.html").stat().st_size > 0)
            self.assertNotIn("pdf", second["files"])
            self.assertFalse((output / "20260715_v2.pdf").exists())
            self.assertEqual(second["stages"]["html"], "passed")

    def test_daily_generation_ignores_invalid_optional_renderer_configuration(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            deck = root / "deck.json"
            deck.write_text(json.dumps({"allow_text_only": True,
                "slides": [{"title": "日报", "body": "轻量文件检查"}]}), encoding="utf-8")
            with patch.dict("os.environ", {"LAB_REPORT_SOFFICE": str(root / "missing-soffice.exe")}):
                result = render_deck.render(deck, root / "out", "daily", daily_report=True)
            self.assertEqual(result["status"], "native_pending")
            self.assertFalse((root / "out" / "daily.pdf").exists())

    def test_editable_result_tables_keep_sources_in_manifest_only(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            image = root / "original-plot.png"
            Image.new("RGB", (400, 300), "white").save(image)
            source = str(root / "measurement.csv")
            table = {"type": "table", "headers": ["相对电平（dB）", "解帧数", "BER", "通道"],
                     "rows": [[-3, "5/5", "2.1e-4", "A"], [0, "5/5", 0, "B"]], "source": source}
            deck = root / "deck.json"
            deck.write_text(json.dumps({"date": "2026-01-01", "slides": [
                {"title": "链路测试", "type": "result", "blocks": [table]},
                {"title": "电平扫描", "type": "result", "source": "internal-record",
                 "blocks": [{"type": "text", "text": "检查发射电平变化对解调的影响。"},
                            {"type": "image", "path": str(image)}, table]},
            ]}), encoding="utf-8")
            result = render_deck.render(deck, root / "out", "daily", daily_report=True)
            presentation = Presentation(result["files"]["pptx"])
            for slide in presentation.slides:
                tables = [shape.table for shape in slide.shapes if shape.has_table]
                self.assertEqual(len(tables), 1)
                self.assertEqual(tables[0].cell(0, 2).text, "BER")
                self.assertEqual(tables[0].cell(1, 2).text, "2.1e-4")
                self.assertEqual(tables[0].cell(2, 2).text, "0")
                self.assertEqual(slide.notes_slide.notes_text_frame.text, "2026-01-01")
            self.assertEqual(result["assets"][0]["path"], str(image))
            self.assertEqual(result["sources"], [{"slide": 1, "source": source},
                                                {"slide": 2, "source": "internal-record"},
                                                {"slide": 2, "source": source}])

    def test_rejects_table_rows_with_mismatched_columns(self):
        deck = {"slides": [{"blocks": [{"type": "table", "headers": ["A", "B"], "rows": [[1]]}]}]}
        with self.assertRaisesRegex(ValueError, "one cell per header"):
            render_deck.validate_deck(deck, Path.cwd())

    def test_group_generation_keeps_compatibility_render_by_default(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            deck = root / "deck.json"
            deck.write_text(json.dumps({"allow_text_only": True,
                "slides": [{"title": "组会", "body": "完整验收流程"}]}), encoding="utf-8")
            def export(pptx, pdf, pages, **kwargs):
                pdf.write_bytes(b"group PDF")
                for page in pages:
                    Image.new("RGB", (1600, 900), "white").save(page)
                kwargs["stage_callback"]("libreoffice", "passed", {})
                kwargs["stage_callback"]("png", "passed", {})
            with patch.object(render_deck, "export_pptx", side_effect=export):
                result = render_deck.render(deck, root / "out", "group")
            self.assertTrue((root / "out" / "group.pdf").is_file())
            self.assertEqual(len(result["files"]["png"]), 1)
            self.assertEqual(result["status"], "rendered_visual_pending")

    def test_summary_body_and_numbered_next_steps_use_separate_editable_regions(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            image = root / "result.png"
            Image.new("RGB", (800, 400), "white").save(image)
            deck = {"date": "20260909", "slides": [
                {"title": "多流系统", "summary": "完成三组软件译码。", "font_sizes": {"title": 31, "body": 19},
                 "blocks": [{"type": "text", "text": "三组均同步通过"}, {"type": "image", "path": str(image)}]},
                {"title": "下一步工作", "type": "next_steps", "next_steps": ["开展实测对比", "补充结果记录"]}]}
            render_deck.make_pptx(deck, render_deck.validate_deck(deck, root), root / "out.pptx")
            slides = Presentation(root / "out.pptx").slides
            texts = [shape for shape in slides[0].shapes if shape.has_text_frame and shape.text]
            self.assertEqual(sum(shape.text == "完成三组软件译码。" for shape in texts), 1)
            self.assertTrue(all("20260909" not in shape.text for shape in texts))
            summary = next(shape for shape in texts if shape.text == "完成三组软件译码。")
            body = next(shape for shape in texts if shape.text == "三组均同步通过")
            picture = next(shape for shape in slides[0].shapes if shape.shape_type == 13)
            self.assertLess(summary.top, body.top)
            self.assertLessEqual(body.left + body.width, picture.left)
            self.assertEqual(body.text_frame.paragraphs[0].runs[0].font.size.pt, 19)
            title = next(shape for shape in texts if shape.text == "多流系统")
            self.assertEqual(title.text_frame.paragraphs[0].runs[0].font.size.pt, 31)
            numbered = [shape for shape in slides[1].shapes if shape.has_text_frame and shape.text.startswith("1.")]
            self.assertEqual(len(numbered), 1)
            self.assertEqual(numbered[0].text, "1. 开展实测对比\n2. 补充结果记录")

    def test_next_steps_cannot_be_intermediate_or_mixed_with_body(self):
        for slides in [
            [{"type": "next_steps", "next_steps": ["Action"]}, {"body": "Result"}],
            [{"type": "next_steps", "next_steps": []}],
            [{"type": "next_steps", "next_steps": ["Action"], "body": "Extra"}],
        ]:
            with self.assertRaises(ValueError):
                render_deck.validate_deck({"allow_text_only": True, "slides": slides}, Path.cwd())

    def test_missing_image_is_rejected_instead_of_creating_a_placeholder(self):
        with tempfile.TemporaryDirectory() as temp:
            with self.assertRaisesRegex(ValueError, "Missing research image"):
                render_deck.validate_deck({"slides": [{"title": "Result", "blocks": [{"type": "image", "path": "missing.png"}]}]}, Path(temp))

    def test_profile_controls_layout_and_six_images_are_preserved(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            picture = root / "photo.png"
            Image.new("RGB", (300, 200), "white").save(picture)
            profile = json.loads(render_deck.PROFILE_PATH.read_text(encoding="utf-8"))
            profile["layout"]["title"].update(box=[0.3, 0.04, 12.5, 0.68], color="123456", font_size=36)
            profile_path = root / "profile.json"
            profile_path.write_text(json.dumps(profile), encoding="utf-8")
            deck = {"profile_path": str(profile_path), "slides": [{"section": "Chapter", "title": "Experiment",
                "layout": "wide-strip", "summary": "Result", "blocks": [{"type": "image", "path": str(picture)} for _ in range(6)]}]}
            render_deck.make_pptx(deck, render_deck.validate_deck(deck, root), root / "out.pptx")
            slide = Presentation(root / "out.pptx").slides[0]
            title = next(s for s in slide.shapes if s.has_text_frame and s.text == "Chapter")
            self.assertAlmostEqual(title.left / 914400, 0.3)
            run = title.text_frame.paragraphs[0].runs[0]
            self.assertEqual(run.font.size.pt, 36)
            self.assertEqual(str(run.font.color.rgb), "123456")
            pictures = [s for s in slide.shapes if s.shape_type == 13]
            self.assertEqual(len(pictures), 6)
            self.assertTrue(all(p.top > pictures[0].top for p in pictures[1:]))
            boxes = render_deck.image_boxes(3, [0, 0, 12, 5], "stacked-left")
            self.assertGreater(boxes[2][3], boxes[0][3])
            self.assertEqual(render_deck.image_boxes(0, [0, 0, 12, 5], None), [])

    def test_text_only_requires_an_explicit_choice(self):
        deck = {"slides": [{"title": "Summary", "body": "Text"}]}
        with self.assertRaisesRegex(ValueError, "No experimental plots"):
            render_deck.validate_deck(deck, Path.cwd())
        deck["allow_text_only"] = True
        self.assertEqual(len(render_deck.validate_deck(deck, Path.cwd())), 1)

    def test_empty_material_and_results_without_images_are_rejected(self):
        with self.assertRaises(ValueError):
            render_deck.validate_deck({"slides": []}, Path.cwd())
        with self.assertRaises(ValueError):
            render_deck.validate_deck({"allow_text_only": True, "slides": [{"type": "result", "body": "Result"}]}, Path.cwd())

    def test_negative_measurements_are_not_stripped_as_bullets(self):
        rows = render_deck.text_rows({"type": "text", "text": "-44 dBm\n- condition\n* another condition"})
        self.assertEqual(rows, [("-44 dBm", False), ("condition", False), ("another condition", False)])

    def test_font_fit_uses_standard_steps_and_preserves_explicit_small_size(self):
        self.assertEqual(render_deck.text_size([("Title", True)], 12, 0.7, 31), 31)
        self.assertEqual(render_deck.text_size([("Title", True)], 12, 0.5, 31), 24)
        self.assertEqual(render_deck.text_size([("Caption", False)], 5, 0.4, 17), 17)
        with self.assertRaisesRegex(ValueError, "does not fit"):
            render_deck.text_size([("Caption", False)], 5, 0.2, 17)

    def test_long_text_requires_rewriting_instead_of_silent_overflow(self):
        with self.assertRaisesRegex(ValueError, "does not fit"):
            render_deck.text_size([("A" * 5000, False)], 3.6, 4.9, 21)

    def test_base_name_cannot_escape_output_directory(self):
        with self.assertRaises(ValueError):
            render_deck.choose_stem(Path.cwd(), "../report")

    def test_active_output_reservation_prevents_name_collisions(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            with render_deck.reserve_stem(root, "report") as first:
                with render_deck.reserve_stem(root, "report") as second:
                    self.assertEqual(first, "report")
                    self.assertEqual(second, "report_v2")
            self.assertFalse(list(root.glob("*.reserve")))

    def test_partial_manifest_and_png_outputs_are_not_overwritten(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            manifest = root / "report.manifest.json"
            manifest.write_text("original", encoding="utf-8")
            self.assertEqual(render_deck.choose_stem(root, "report"), "report_v2")
            (root / "report_v2_01.png").write_bytes(b"retained")
            self.assertEqual(render_deck.choose_stem(root, "report"), "report_v3")
            self.assertEqual(manifest.read_text(encoding="utf-8"), "original")

    def test_svg_is_rendered_with_existing_image_runtime(self):
        sharp = Path.home() / ".cache/codex-runtimes/codex-primary-runtime/dependencies/node/node_modules/sharp"
        if not shutil.which("node") or not sharp.is_dir():
            self.skipTest("Existing Node/sharp runtime is not available")
        with tempfile.TemporaryDirectory() as temp:
            source = Path(temp) / "plot.svg"
            original = b'<svg xmlns="http://www.w3.org/2000/svg" width="200" height="120"><rect width="200" height="120" fill="white"/><path d="M10 100L90 60L180 20" stroke="blue" fill="none"/></svg>'
            source.write_bytes(original)
            raster = render_deck.raster_bytes(source)
            self.assertTrue(raster.startswith(b"\x89PNG"))
            self.assertEqual(original, source.read_bytes())

    def test_optional_speaker_notes_append_to_notes_and_manifest(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            deck = root / "deck.json"
            deck.write_text(json.dumps({
                "date": "2026-05-18",
                "allow_text_only": True,
                "slides": [
                    {"title": "常规页", "body": "无备注页保持旧行为。"},
                    {"title": "带备注页", "body": "仅保留核心结果与必要条件。",
                     "speaker_notes": "异常剔除：首组预热样本未计入；通道 2 串联固定衰减器。"},
                ],
            }), encoding="utf-8")
            result = render_deck.render(deck, root / "out", "daily", daily_report=True)
            presentation = Presentation(result["files"]["pptx"])
            self.assertEqual(presentation.slides[0].notes_slide.notes_text_frame.text, "2026-05-18")
            self.assertEqual(
                presentation.slides[1].notes_slide.notes_text_frame.text,
                "2026-05-18\n异常剔除：首组预热样本未计入；通道 2 串联固定衰减器。",
            )
            self.assertEqual(
                result["speaker_notes"],
                [{"slide": 2, "notes": "异常剔除：首组预热样本未计入；通道 2 串联固定衰减器。"}],
            )
        with self.assertRaisesRegex(ValueError, "speaker_notes must be a string"):
            render_deck.validate_deck({"allow_text_only": True, "slides": [{"title": "错类型", "body": "x", "speaker_notes": ["a"]}]}, Path.cwd())

    def test_proportional_table_widths_conserve_unity_and_keep_14pt_minimum(self):
        cases = [
            [["单列表头"], ["单列长内容验证"]],
            [["方案名称", "余量"], ["零中频直接正交收发链路方案（含数字镜像校准与自动增益控制）" * 2, "+6.8 dB"]],
            [["方案", "带宽", "增益"], ["宽带数字预失真实验组", "100 MHz", "21 dB"]],
            [["测试场景说明", "A", "B", "C", "D"], ["高机动场景下波束重捕闭环仿真汇总（含随机种子统计）" * 2, "0", "1", "2", "3"]],
            [["C1", "C2", "C3", "C4", "C5", "C6"], ["长首列描述文本测试", "1", "2", "3", "4", "5"]],
        ]
        for rows in cases:
            shares = render_deck.proportional_column_shares(rows)
            self.assertEqual(len(shares), len(rows[0]))
            self.assertEqual(sum(shares), 1.0)
            naive = 0.0
            for s in shares:
                naive += s
            self.assertEqual(naive, 1.0)
            if len(rows[0]) == 2:
                self.assertGreaterEqual(min(shares), 0.12 - 1e-9)
                self.assertLessEqual(max(shares), 0.72 + 1e-9)
            elif 4 <= len(rows[0]) <= 5:
                self.assertGreaterEqual(min(shares), 0.12 - 1e-9)
                self.assertLessEqual(max(shares), 0.50 + 1e-9)
        import random
        rng = random.Random(42)
        for _ in range(200):
            ncol = rng.randint(2, 6)
            headers = ["H" * rng.randint(1, 20) for _ in range(ncol)]
            body = ["B" * rng.randint(1, 60) for _ in range(ncol)]
            shares = render_deck.proportional_column_shares([headers, body])
            naive = 0.0
            for s in shares:
                naive += s
            self.assertEqual(naive, 1.0)
        # Tall 24 pt two-line rows retain >= 0.99 in height (never truncated to 0.76 in); legacy <12 pt remains allowed
        tall_block = {"headers": ["指标名称", "测试说明"], "rows": [["邻道抑制", "五阶记忆多项式数字预失真开启前后上邻道与下邻道功率泄漏对比说明"]]}
        sz_tall, _, tall_heights = render_deck.plan_table(tall_block, [0, 0, 10.0, 4.0], 24, strict_density=False)
        self.assertEqual(sz_tall, 24.0)
        self.assertGreaterEqual(tall_heights[1], 0.98)
        sz_legacy, _, _ = render_deck.plan_table({"headers": ["A", "B"], "rows": [["1", "2"]]}, [0, 0, 6.0, 2.0], 11, strict_density=False)
        self.assertEqual(sz_legacy, 11.0)
        with self.assertRaisesRegex(ValueError, "below 14 pt minimum"):
            render_deck.plan_table({"headers": ["A", "B"], "rows": [["1", "2"]]}, [0, 0, 6.0, 2.0], 11, strict_density=True)
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            deck = {
                "strict_density": True,
                "slides": [{
                    "project": "宽带无线传输",
                    "title": "双通道解调测试汇总",
                    "summary": "两通道连续十万帧均实现零误包。",
                    "type": "result",
                    "archetype": "table",
                    "blocks": [{
                        "type": "table",
                        "headers": ["接收通道与工作配置说明", "信号带宽", "实测 EVM", "误包数"],
                        "rows": [
                            ["通道 1（开启五阶记忆多项式预失真）", "100 MHz", "3.1%", "0"],
                            ["通道 2（常规线性均衡对照）", "100 MHz", "6.4%", "0"],
                        ],
                        "highlight_rows": [0],
                    }],
                }],
            }
            out = root / "proportional.pptx"
            render_deck.make_pptx(deck, render_deck.validate_deck(deck, root, daily_report=True, require_archetype=True), out, strict_density=True)
            prs = Presentation(out)
            tbl_shape = next(s for s in prs.slides[0].shapes if s.has_table)
            tbl = tbl_shape.table
            self.assertEqual(sum(col.width for col in tbl.columns), tbl_shape.width)
            self.assertEqual(tbl_shape.width, int(render_deck.Inches(12.85)))
            self.assertGreater(tbl.columns[0].width, tbl.columns[3].width * 1.5)
            for r_idx in range(3):
                for c_idx in range(4):
                    cell = tbl.cell(r_idx, c_idx)
                    self.assertGreaterEqual(cell.text_frame.paragraphs[0].runs[0].font.size.pt, 14)
                    children = [el.tag.rsplit("}", 1)[-1] for el in cell._tc.tcPr]
                    self.assertLess(children.index("lnB"), children.index("solidFill"))
            self.assertTrue(tbl.cell(1, 0).text_frame.paragraphs[0].runs[0].font.bold)
            self.assertFalse(tbl.cell(2, 0).text_frame.paragraphs[0].runs[0].font.bold)

    def test_four_clean_archetypes_and_pure_two_column_deck_without_allow_text_only(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            pure_two_col = {
                "slides": [
                    {"type": "overview", "title": "今日工作总览", "overview_items": [{"lead": "变频架构选型", "text": "完成两套方案对比。"}]},
                    {
                        "project": "通信载荷项目",
                        "title": "两套射频变频架构对比",
                        "summary": "零中频方案减少一级中频滤波，适合紧凑板级布局。",
                        "type": "comparison",
                        "archetype": "two-column",
                        "columns": [
                            {"heading": "零中频直接正交架构", "points": ["省去中频声表滤波器与第二本振", "需在基带数字域补偿收发两端镜像"]},
                            {"heading": "二次变频超外差架构", "points": ["镜像抑制可由射频与中频腔体分担", "板级体积与整机供电功耗较高"]},
                        ],
                    },
                    {"type": "next_steps", "title": "下一步工作", "next_steps": ["开展发射通道板级联调"]},
                ],
            }
            slides = render_deck.validate_deck(pure_two_col, root, daily_report=True, require_archetype=True)
            out_two_col = root / "two_col.pptx"
            render_deck.make_pptx(pure_two_col, slides, out_two_col, strict_density=True)
            prs_two = Presentation(out_two_col)
            self.assertEqual(len(prs_two.slides), 3)
            self.assertTrue(any("零中频直接正交架构" in s.text for s in prs_two.slides[1].shapes if s.has_text_frame))

            wide_img = root / "wide.png"
            tall_img = root / "tall.png"
            Image.new("RGB", (1000, 420), "#3B82F6").save(wide_img)
            Image.new("RGB", (480, 420), "#10B981").save(tall_img)
            mixed_deck = {
                "slides": [
                    {
                        "project": "宽带无线传输",
                        "title": "宽幅频谱单图零文字页",
                        "summary": "通带内平坦度优于 1.2 dB。",
                        "type": "result",
                        "archetype": "figure",
                        "blocks": [{"type": "image", "path": str(wide_img), "caption": "归一化发射频谱实测曲线\n室温与等输入功率条件"}],
                    },
                    {
                        "project": "宽带无线传输",
                        "title": "窄图配右侧条件短句页",
                        "summary": "等输入功率下解调误差向量幅度保持稳定。",
                        "type": "result",
                        "archetype": "figure",
                        "blocks": [
                            {"type": "text", "text": "测试在室温与固定中频衰减条件下完成。\n两通道采用相同训练序列长度。"},
                            {"type": "image", "path": str(tall_img), "caption": "接收星座图"},
                        ],
                    },
                    {
                        "project": "宽带无线传输",
                        "title": "双图配底部简表页",
                        "summary": "串联两级腔体后阻带抑制提升至 50 dB 以上。",
                        "type": "result",
                        "archetype": "dual-figure",
                        "blocks": [
                            {"type": "image", "path": str(wide_img), "caption": "通带插损曲线"},
                            {"type": "image", "path": str(tall_img), "caption": "阻带抑制曲线"},
                            {"type": "table", "headers": ["样品编号", "通带插损", "阻带抑制"], "rows": [["S1", "0.65 dB", "52 dB"], ["S2", "0.71 dB", "54 dB"]]},
                        ],
                    },
                ],
            }
            out_mixed = root / "archetypes.pptx"
            render_deck.make_pptx(mixed_deck, render_deck.validate_deck(mixed_deck, root, daily_report=True, require_archetype=True), out_mixed, strict_density=True)
            prs_mix = Presentation(out_mixed)
            self.assertEqual(len(prs_mix.slides), 3)
            # Top 2-line explicit-newline caption gets 0.56 in height and sits above picture
            cap_shape = next(s for s in prs_mix.slides[0].shapes if s.has_text_frame and "归一化发射频谱" in s.text)
            pic_shape = next(s for s in prs_mix.slides[0].shapes if s.shape_type == 13)
            self.assertEqual(len(cap_shape.text_frame.paragraphs), 2)
            self.assertAlmostEqual(cap_shape.height / 914400, 0.56, places=2)
            self.assertLessEqual(cap_shape.top + cap_shape.height, pic_shape.top + render_deck.Inches(0.01))

    def test_colon_label_gate_allows_technical_expressions_and_isolates_legacy_scope(self):
        allowed = [
            "IF: -5 dBm，射频驱动输出 +5 dBm",
            "采用 A:B 功率比完成两路合成",
            "14:30 完成连续采样验证",
            "上午11：30 完成低温箱复测",
            "第2：3组抽头权重保持不变",
            "测试流程符合 IEEE 802.11:2020 规范",
        ]
        for sentence in allowed:
            with self.subTest(allowed=sentence):
                self.assertIsNone(render_deck.has_colon_prefix_label(sentence))
        rejected = [
            "• 表贴降本：采用表贴封装不限进口芯片",
            "1. 四字标签：说明文字",
            "• 1. 四字标签：说明文字",
            "（1）四字标签：说明文字",
            "**1.** 四字标签：说明文字",
            "**（1）** 四字标签：说明文字",
            "【1】四字标签：说明文字",
            "- (2) **发射模块**：输出功率满足要求",
            "**MODULE_A**：说明文字",
            "ADC2板卡：已完成上位机接口联调",
            "**发射模块**：输出功率满足要求",
            "【测试结论】：全频段零误码",
            "结果表明：新方案误码性能更优",
        ]
        for sentence in rejected:
            with self.subTest(rejected=sentence):
                self.assertIsNotNone(render_deck.has_colon_prefix_label(sentence))
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            img = root / "plot.png"
            Image.new("RGB", (400, 300), "white").save(img)
            # Legacy Python render() without archetype keeps old freeform text working
            legacy_deck = root / "legacy.json"
            legacy_deck.write_text(json.dumps({
                "slides": [{"title": "旧版兼容", "blocks": [{"type": "text", "text": "1. 说明：保持普通正文。"}, {"type": "image", "path": str(img)}]}]
            }, ensure_ascii=False), encoding="utf-8")
            res = render_deck.render(legacy_deck, root / "out", "legacy", daily_report=True)
            self.assertTrue(Path(res["files"]["pptx"]).is_file())
            # Strict archetype slide rejects colon prefix label
            strict_bad = {
                "slides": [{"project": "项目A", "title": "测试", "archetype": "figure",
                            "blocks": [{"type": "text", "text": "ADC2板卡：已完成联调"}, {"type": "image", "path": str(img)}]}]
            }
            with self.assertRaisesRegex(ValueError, "colon prefix label"):
                render_deck.validate_deck(strict_bad, root, daily_report=True, require_archetype=True)

    def test_strict_density_and_validate_only_cli_match_daily_render_enforcement(self):
        import contextlib
        import io

        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            img = root / "fig.png"
            Image.new("RGB", (600, 400), "white").save(img)
            comma_svg = root / "comma.svg"
            comma_svg.write_text(
                '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0, 0, 800, 360"><rect width="800" height="360" fill="white"/></svg>',
                encoding="utf-8",
            )
            corrupt_png = root / "corrupt.png"
            corrupt_png.write_bytes(b"not-a-valid-png")
            jpg_buf = io.BytesIO()
            Image.new("RGB", (640, 480), "#2563EB").save(jpg_buf, format="JPEG", quality=95)
            truncated_jpg = root / "truncated.jpg"
            truncated_jpg.write_bytes(jpg_buf.getvalue()[: max(64, len(jpg_buf.getvalue()) // 3)])
            bad_ns_svg = root / "bad_ns.svg"
            bad_ns_svg.write_text(
                '<svg xmlns="http://example.com/not-svg" viewBox="0, 0, 800, 360"><rect width="800" height="360" fill="white"/></svg>',
                encoding="utf-8",
            )

            # Comma-separated viewBox resolves without calling raster_bytes or writing to disk; 24 pt 2-line caption gets >= 0.85 in
            with patch.object(render_deck, "raster_bytes", side_effect=AssertionError("should not rasterize viewBox SVG")):
                self.assertEqual(render_deck._image_dimensions(comma_svg), (800, 360))
            _, cap_sz_24, cap_h_24, _ = render_deck._plan_caption(
                {"caption": "上行测试条件\n下行状态说明"}, 6.0, 4.0, 24.0, strict=True, default_position="top", default_height=0.36, slide_no=1
            )
            self.assertEqual(cap_sz_24, 24.0)
            self.assertGreaterEqual(cap_h_24, 0.85)

            # 1. Missing archetype (including columns without archetype) rejected by BOTH --validate-only and CLI --daily-report
            for fname, slide_obj in (
                ("no_arch.json", {"project": "项目A", "title": "缺原型", "type": "result", "blocks": [{"type": "image", "path": str(img)}]}),
                ("cols_no_arch.json", {"project": "项目A", "title": "双栏漏原型", "type": "comparison",
                                       "columns": [{"heading": "方案甲", "points": ["要点一"]}, {"heading": "方案乙", "points": ["要点二"]}]}),
            ):
                p = root / fname
                p.write_text(json.dumps({"slides": [slide_obj]}, ensure_ascii=False), encoding="utf-8")
                buf = io.StringIO()
                with contextlib.redirect_stdout(buf):
                    code = render_deck.main(["--deck", str(p), "--validate-only", "--daily-report"])
                self.assertEqual(code, 1)
                report = json.loads(buf.getvalue())
                self.assertFalse(report["ok"])
                self.assertEqual(report["errors"][0]["rule"], "missing_archetype")
            self.assertFalse((root / "out").exists())

            no_arch = root / "no_arch.json"
            buf_render = io.StringIO()
            with contextlib.redirect_stdout(buf_render):
                code_render = render_deck.main(["--deck", str(no_arch), "--output-dir", str(root / "out"), "--base-name", "daily", "--daily-report"])
            self.assertEqual(code_render, 1)
            self.assertIn("archetype", json.loads(buf_render.getvalue())["error"])

            # 2. Invalid flag combinations (including empty strings) exit with code 2; missing --config returns structured JSON error
            for bad_flags in (
                ["--deck", str(no_arch), "--validate-only", "--output-dir", str(root)],
                ["--deck", str(no_arch), "--validate-only", "--output-dir="],
                ["--deck", str(no_arch), "--validate-only", "--base-name="],
                ["--resume-manifest", "m.json", "--validate-only"],
                ["--deck", str(no_arch), "--validate-only", "--pdf-render"],
            ):
                with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as ctx:
                    render_deck.main(bad_flags)
                self.assertEqual(ctx.exception.code, 2)

            buf_cfg = io.StringIO()
            with contextlib.redirect_stdout(buf_cfg):
                cfg_code = render_deck.main(["--deck", str(no_arch), "--validate-only", "--config", str(root / "missing-cfg.json")])
            self.assertEqual(cfg_code, 1)
            cfg_report = json.loads(buf_cfg.getvalue())
            self.assertFalse(cfg_report["ok"])
            self.assertEqual(cfg_report["errors"][0]["rule"], "config")

            # Auto-discovered broken lab-report.local.json without --config also returns rule="config"
            auto_dir = root / "broken_local_cfg"
            auto_dir.mkdir()
            (auto_dir / "lab-report.local.json").write_text("{broken json", encoding="utf-8")
            auto_deck = auto_dir / "deck.json"
            auto_deck.write_text(json.dumps({"allow_text_only": True, "slides": [{"title": "T", "body": "B"}]}), encoding="utf-8")
            buf_auto = io.StringIO()
            with contextlib.redirect_stdout(buf_auto):
                auto_code = render_deck.main(["--deck", str(auto_deck), "--validate-only", "--daily-report"])
            self.assertEqual(auto_code, 1)
            self.assertEqual(json.loads(buf_auto.getvalue())["errors"][0]["rule"], "config")

            # 3. >5 columns, dual-figure 3-way pileup, 3-line/multiline caption, multiline summary, and corrupt dual-figure image rejected
            bad_cases = [
                (
                    {"slides": [{"project": "P", "title": "六列表", "archetype": "table",
                                 "blocks": [{"type": "table", "headers": ["A", "B", "C", "D", "E", "F"], "rows": [[1, 2, 3, 4, 5, 6]]}]}]},
                    "table_columns",
                ),
                (
                    {"slides": [{"project": "P", "title": "三件套混塞", "archetype": "dual-figure",
                                 "blocks": [{"type": "image", "path": str(img)}, {"type": "image", "path": str(img)},
                                            {"type": "table", "headers": ["A", "B"], "rows": [[1, 2]]},
                                            {"type": "text", "text": "多余补充短句"}]}]},
                    "archetype_blocks",
                ),
                (
                    {"slides": [{"project": "P", "title": "超长双图图题", "archetype": "dual-figure",
                                 "blocks": [{"type": "image", "path": str(img), "caption": "这是一段故意写得非常非常长以至于在双图并排六英寸宽度下必然超过两行的测试图题文字" * 2},
                                            {"type": "image", "path": str(img), "caption": "正常图题"}]}]},
                    "caption_overflow",
                ),
                (
                    {"slides": [{"project": "P", "title": "显式三行图题", "archetype": "figure",
                                 "blocks": [{"type": "image", "path": str(img), "caption": "第一行\n第二行\n第三行"}]}]},
                    "caption_overflow",
                ),
                (
                    {"slides": [{"project": "P", "title": "多行红条", "summary": "第一行\n第二行", "archetype": "figure",
                                 "blocks": [{"type": "image", "path": str(img)}]}]},
                    "summary_overflow",
                ),
                (
                    {"slides": [{"project": "P", "title": "损坏图片", "archetype": "dual-figure",
                                 "blocks": [{"type": "image", "path": str(img)}, {"type": "image", "path": str(corrupt_png)}]}]},
                    "invalid_image",
                ),
                (
                    {"slides": [{"project": "P", "title": "截断JPEG", "archetype": "dual-figure",
                                 "blocks": [{"type": "image", "path": str(img)}, {"type": "image", "path": str(truncated_jpg)}]}]},
                    "invalid_image",
                ),
                (
                    {"slides": [{"project": "P", "title": "非法SVG命名空间", "archetype": "figure",
                                 "blocks": [{"type": "image", "path": str(bad_ns_svg)}]}]},
                    "invalid_image",
                ),
                (
                    {"slides": [{"project": "P", "title": "正文几何溢出", "archetype": "dual-figure",
                                 "blocks": [{"type": "image", "path": str(img)}, {"type": "image", "path": str(img)},
                                            {"type": "text", "text": "这是一段故意写得很长以至于在双图底部文本框内按 18 pt 无法容纳的测试说明文字。" * 5}]}]},
                    "body_overflow",
                ),
            ]
            for idx, (payload, expected_rule) in enumerate(bad_cases):
                path = root / f"bad_{idx}.json"
                path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
                res = render_deck.validate_deck_cli(path, daily_report=True)
                self.assertFalse(res["ok"], expected_rule)
                self.assertEqual(res["errors"][0]["rule"], expected_rule)

            # 4. Valid archetype deck (including comma-viewBox SVG and a >48 raw-char ASCII-heavy sentence that fits at >=18 pt)
            good = root / "good.json"
            good.write_text(json.dumps({
                "slides": [{
                    "project": "宽带无线传输",
                    "title": "实测频谱",
                    "summary": "带内平坦度优于 1.2 dB。",
                    "type": "result",
                    "archetype": "figure",
                    "blocks": [
                        {"type": "text", "text": "IF: -5 dBm，1500–2400 MHz 方案在 40–55 dB 余量下最小载波间隔约 0.93–1.04 GHz，上午11：30 完成复测。"},
                        {"type": "image", "path": str(comma_svg), "caption": "频谱曲线"},
                    ],
                }]
            }, ensure_ascii=False), encoding="utf-8")
            buf_ok = io.StringIO()
            with contextlib.redirect_stdout(buf_ok):
                self.assertEqual(render_deck.main(["--deck", str(good), "--validate-only", "--daily-report"]), 0)
            ok_payload = json.loads(buf_ok.getvalue())
            self.assertTrue(ok_payload["ok"])
            self.assertEqual(ok_payload["errors"], [])

    def test_overview_start_index_continuation_and_validation(self) -> None:
        import contextlib
        import io
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            deck_path = root / "overview_cont.json"
            deck_path.write_text(json.dumps({
                "title": "今日工作汇报",
                "allow_text_only": True,
                "slides": [
                    {
                        "type": "overview",
                        "title": "今日工作总览",
                        "font_sizes": {"body": 22},
                        "overview_items": [
                            {"lead": "项目一", "text": "完成第一项实测。"},
                            {"lead": "项目二", "text": "完成第二项预算。"},
                            {"lead": "项目三", "text": "完成第三项联调。"},
                        ],
                    },
                    {
                        "type": "overview",
                        "title": "今日工作总览（续）",
                        "font_sizes": {"body": 22},
                        "overview_start_index": 4,
                        "overview_items": [
                            {"lead": "项目四", "text": "完成第四项修订。"},
                            {"lead": "项目五", "text": "完成第五项核对。"},
                        ],
                    },
                ],
            }, ensure_ascii=False), encoding="utf-8")
            validated = render_deck.validate_deck(
                json.loads(deck_path.read_text(encoding="utf-8")),
                root,
                daily_report=True,
                require_archetype=True,
            )
            cont_blocks = validated[1]["blocks"]
            self.assertEqual(cont_blocks[0]["bold_prefix"], "4. 项目四：")
            self.assertEqual(cont_blocks[1]["bold_prefix"], "5. 项目五：")
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                self.assertEqual(render_deck.main(["--deck", str(deck_path), "--validate-only", "--daily-report"]), 0)
            self.assertTrue(json.loads(buf.getvalue())["ok"])

            for bad_slide in [
                {"type": "overview", "title": "续页", "overview_start_index": 0, "overview_items": [{"lead": "A", "text": "x"}]},
                {"type": "overview", "title": "续页", "overview_start_index": True, "overview_items": [{"lead": "A", "text": "x"}]},
                {"type": "overview", "title": "续页", "overview_start_index": "4", "overview_items": [{"lead": "A", "text": "x"}]},
                {"type": "overview", "title": "续页", "overview_start_index": 4, "blocks": [{"type": "text", "text": "4. A"}]},
            ]:
                with self.assertRaises(render_deck.DeckValidationError) as ctx:
                    render_deck.validate_deck({"allow_text_only": True, "slides": [bad_slide]}, root, require_archetype=True)
                self.assertEqual(ctx.exception.rule, "overview_items")

    def test_table_rebalance_avoids_single_char_orphan_wraps(self) -> None:
        block = {
            "headers": ["调制方式与编码率", "线路速率 (Gbps)", "净速率 (Gbps)", "各路信噪比范围 (dB)", "译码结果"],
            "rows": [
                ["16QAM 8/9（短帧）", "60.0", "38.4（长帧折算 47.1）", "14.2–15.1", "0 / 240 块"],
                ["32QAM 5/6（短帧）", "75.0", "44.4（长帧折算 54.5）", "14.0–15.3", "0 / 320 块"],
                ["64QAM 3/4（短帧）", "90.0", "47.5（长帧折算 58.3）", "14.1–15.0", "0 / 400 块"],
                ["64QAM（长帧，4 路 4/5、2 路 3/4）", "96.8", "67.2（发送端）", "13.9–15.8", "4 路无错块，正优化功率"],
            ],
            "highlight_rows": [2],
        }
        area = [0.24, 2.7, 12.85, 4.2]
        size, col_widths, row_heights = render_deck.plan_table(block, area, 16, strict_density=True)
        self.assertGreaterEqual(size, 14.0)
        self.assertLessEqual(size, 16.0)
        self.assertAlmostEqual(sum(col_widths), area[2], places=6)
        # Rebalanced widths + size selection keep parenthesized short cells on one clean line (no lone '）' wrap).
        padding_x = 0.08
        for col_idx, sample, is_bold in [
            (2, "47.5（长帧折算 58.3）", True),
            (4, "4 路无错块，正优化功率", False),
        ]:
            usable_em = (col_widths[col_idx] - 2 * padding_x - 0.04) * 72.0 / size
            cell_em = render_deck._visual_em_width(sample) * (1.06 if is_bold else 1.02)
            self.assertLessEqual(cell_em, usable_em)
        self.assertLessEqual(sum(row_heights), area[3] + 1e-6)

    def test_table_rebalance_borrows_from_two_line_columns_and_keeps_units_intact(self) -> None:
        # All three wide columns wrap onto 2 lines (no 1-line donor exists); Col 0 needs width to avoid 1-char orphan wraps.
        four_col = {
            "headers": ["处理模块", "主要瓶颈问题", "核心改进做法", "离线核验结果"],
            "rows": [
                ["信号预处理模块", "高码率连续采集下缓存易满且组合路径偏长", "将数据缓存迁入独立时钟域并拆分为多级流水处理与停流清零", "连续两千帧离线回放无溢出，多级流水输出逐点一致"],
                ["参数校准模块", "单步串行访存难以满足双工读写吞吐需求", "改为多笔并行长突发访存并补齐结束阶段的尾数据排空逻辑", "高延迟仿真条件下双工通道有效利用率稳定达标"],
                ["接口调度模块", "跨模块组合路径偏长且停机状态恢复存在异常", "在关键边界插入寄存器切片、按整帧停机并补齐状态查询命令", "顶层综合检查与全部基础行为仿真用例均已通过"],
            ],
        }
        area = [0.24, 2.3, 12.85, 4.8]
        size, col_widths, row_heights = render_deck.plan_table(four_col, area, 15, strict_density=True)
        self.assertGreaterEqual(size, 14.0)
        self.assertAlmostEqual(sum(col_widths), area[2], places=6)
        self.assertGreater(col_widths[0], 0.12 * area[2])
        self.assertLessEqual(sum(row_heights), area[3] + 1e-6)
        fits, _, orphans, wrapped_headers, wrapped_short = render_deck._analyze_table_layout(
            [four_col["headers"], *four_col["rows"]], col_widths, size, 0.08, 0.05, set(), allow_short_wrap=True
        )
        self.assertTrue(fits)
        self.assertEqual(orphans, [])
        self.assertEqual(wrapped_headers, 0)
        self.assertEqual(wrapped_short, 0)

        # Decimal numbers never split at '.' and common engineering units stay glued to their numbers.
        tokens = [tok for tok, _ in render_deck._tokenize_for_wrap("100/200 MS/s，12.5/25.0 s，10.50 Gb/s")]
        self.assertIn("100/200\u00a0MS/s，", tokens)
        self.assertIn("12.5/25.0", tokens)
        self.assertIn("10.50\u00a0Gb/s", tokens)

    def test_strict_validation_blocks_unavoidable_table_orphan_wrap(self) -> None:
        import contextlib
        import io

        # 5 symmetric columns hitting orphan lengths across 16/15/14 pt even after column-width nudging.
        symmetric_orphan_table = {
            "type": "table",
            "headers": ["指标一", "指标二", "指标三", "指标四", "指标五"],
            "rows": [
                ["测" * 11] * 5,
                ["测" * 12] * 5,
                ["测" * 13] * 5,
                ["测" * 14] * 5,
            ],
        }
        # Single-column table hitting orphan lengths at 16 pt (56), 15 pt (60), and 14 pt (64) with no neighbor column.
        one_col_orphan_table = {
            "type": "table",
            "headers": ["说明"],
            "rows": [["测" * 56], ["测" * 60], ["测" * 64]],
        }
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for idx, tbl in enumerate((symmetric_orphan_table, one_col_orphan_table)):
                deck_path = root / f"orphan_{idx}.json"
                deck_path.write_text(json.dumps({
                    "slides": [{
                        "project": "示例项目",
                        "title": "表格孤立单字拦截测试",
                        "summary": "校验阶段应直接拦截无法消除的孤立单字换行。",
                        "type": "result",
                        "archetype": "table",
                        "blocks": [tbl],
                    }]
                }, ensure_ascii=False), encoding="utf-8")
                buf = io.StringIO()
                with contextlib.redirect_stdout(buf):
                    code = render_deck.main(["--deck", str(deck_path), "--validate-only", "--daily-report"])
                self.assertEqual(code, 1)
                report = json.loads(buf.getvalue())
                self.assertFalse(report["ok"])
                self.assertEqual(report["errors"][0]["rule"], "table_orphan_wrap")
                self.assertIn("orphan wrap", report["errors"][0]["message"])

        # Legacy non-strict mode keeps compatibility instead of raising on unavoidable orphan wraps.
        legacy_size, _, _ = render_deck.plan_table(one_col_orphan_table, [0.24, 1.58, 12.85, 5.60], 16, strict_density=False)
        self.assertLessEqual(legacy_size, 16.0)


if __name__ == "__main__":
    unittest.main()


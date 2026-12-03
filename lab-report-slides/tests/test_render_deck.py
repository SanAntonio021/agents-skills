import json
import sys
import tempfile
import unittest
import zipfile
import shutil
from unittest.mock import patch
from types import SimpleNamespace
from pathlib import Path

from PIL import Image
from pptx import Presentation

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import render_deck  # noqa: E402


class RenderDeckTests(unittest.TestCase):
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
                "date": "2026-12-02",
                "allow_text_only": True,
                "slides": [
                    {"title": "常规页", "body": "无备注页保持旧行为。"},
                    {"title": "带备注页", "body": "仅保留核心结果与必要条件。",
                     "speaker_notes": "坏点剔除：9 点未上电未计入；终端 B 对调双工口。"},
                ],
            }), encoding="utf-8")
            result = render_deck.render(deck, root / "out", "daily", daily_report=True)
            presentation = Presentation(result["files"]["pptx"])
            self.assertEqual(presentation.slides[0].notes_slide.notes_text_frame.text, "2026-12-02")
            self.assertEqual(
                presentation.slides[1].notes_slide.notes_text_frame.text,
                "2026-12-02\n坏点剔除：9 点未上电未计入；终端 B 对调双工口。",
            )
            self.assertEqual(
                result["speaker_notes"],
                [{"slide": 2, "notes": "坏点剔除：9 点未上电未计入；终端 B 对调双工口。"}],
            )
        with self.assertRaisesRegex(ValueError, "speaker_notes must be a string"):
            render_deck.validate_deck({"allow_text_only": True, "slides": [{"title": "错类型", "body": "x", "speaker_notes": ["a"]}]}, Path.cwd())


if __name__ == "__main__":
    unittest.main()


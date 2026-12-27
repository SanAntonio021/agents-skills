"""Structural regressions from duplicate paragraph formatting in a text edit."""
from __future__ import annotations

import io
import subprocess
import sys
import tempfile
import unittest
import zipfile
from contextlib import redirect_stdout
from pathlib import Path

OFFICE_DIR = Path(__file__).parents[1] / "scripts" / "office"
sys.path.insert(0, str(OFFICE_DIR))
from validators.pptx import PPTXSchemaValidator

DML = "http://schemas.openxmlformats.org/drawingml/2006/main"


class TextFormatValidationTests(unittest.TestCase):
    def check(self, body, part="ppt/slides/slide1.xml", original=False):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp) / "unpacked"
            path = root / part
            path.parent.mkdir(parents=True)
            content = f'<root xmlns:a="{DML}">{body}</root>'.encode()
            path.write_bytes(content)
            baseline = Path(temp) / "original.pptx"
            if original:
                with zipfile.ZipFile(baseline, "w") as archive:
                    archive.writestr(part, content)
            validator = PPTXSchemaValidator(root, baseline if original else None)
            output = io.StringIO()
            with redirect_stdout(output):
                valid = validator.validate_text_format_singletons()
            self.assertEqual(path.read_bytes(), content, "Validation must be read-only")
            return valid, output.getvalue()

    def test_all_singleton_locations_rejected_with_or_without_baseline(self):
        pairs = [("p", "pPr"), ("p", "endParaRPr"), ("fld", "pPr")]
        pairs += [(parent, "rPr") for parent in ("r", "br", "fld")]
        pairs += [(parent, "defRPr") for parent in (
            "pPr", "defPPr", *(f"lvl{i}pPr" for i in range(1, 10)))]
        for parent, child in pairs:
            for original in (False, True):
                with self.subTest(parent=parent, child=child, original=original):
                    valid, message = self.check(
                        f'<a:{parent}><a:{child}/><a:{child}/></a:{parent}>',
                        original=original,
                    )
                    self.assertFalse(valid)
                    self.assertIn("ppt/slides/slide1.xml", message)
                    self.assertIn(f"duplicate a:{child}", message)
                    self.assertIn(f"XPath: /root/a:{parent}/a:{child}[1]", message)

    def test_other_text_parts_are_checked(self):
        for directory in ("charts", "slideLayouts", "slideMasters", "notesSlides",
                          "notesMasters", "handoutMasters", "theme"):
            with self.subTest(directory=directory):
                self.assertFalse(self.check('<a:p><a:pPr/><a:pPr/></a:p>',
                                           f"ppt/{directory}/part1.xml")[0])

    def test_distinct_paragraphs_runs_and_levels_are_allowed(self):
        body = '<a:p><a:pPr><a:defRPr/></a:pPr><a:r><a:rPr/></a:r>'
        body += '<a:r><a:rPr/></a:r><a:endParaRPr/></a:p>'
        body += body
        body += '<a:lstStyle><a:lvl1pPr><a:defRPr/></a:lvl1pPr>'
        body += '<a:lvl2pPr><a:defRPr/></a:lvl2pPr></a:lstStyle>'
        self.assertTrue(self.check(body)[0])

    def test_namespace_and_direct_parent_scope(self):
        # Same local names from unrelated extensions and separate parents are not duplicates.
        self.assertTrue(self.check(
            '<x:p xmlns:x="urn:custom"><x:pPr/><x:pPr/></x:p>'
            '<a:p><a:pPr/><extension><a:pPr/></extension></a:p>'
        )[0])

    def test_minimal_package_cli_rejects_defect_even_in_original(self):
        from copy import deepcopy
        from lxml import etree
        from pptx import Presentation
        from pptx.util import Inches

        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            clean, broken = root / "clean.pptx", root / "broken.pptx"
            presentation = Presentation()
            slide = presentation.slides.add_slide(presentation.slide_layouts[6])
            paragraph = slide.shapes.add_textbox(Inches(1), Inches(1), Inches(5),
                                                 Inches(2)).text_frame.paragraphs[0]
            paragraph.text = "Short frame: 224,768 samples"
            paragraph.space_after = Inches(0)
            presentation.save(clean)
            with zipfile.ZipFile(clean) as source, zipfile.ZipFile(broken, "w") as target:
                for item in source.infolist():
                    content = source.read(item.filename)
                    if item.filename == "ppt/slides/slide1.xml":
                        xml = etree.fromstring(content)
                        ppr = xml.find(f".//{{{DML}}}pPr")
                        ppr.addnext(deepcopy(ppr))
                        content = etree.tostring(xml, xml_declaration=True, encoding="UTF-8")
                    target.writestr(item, content)
            for original in (None, clean, broken):
                for candidate, expected in ((broken, 1), (clean, 0)):
                    with self.subTest(candidate=candidate.name, original=original):
                        command = [sys.executable, "-X", "utf8", str(OFFICE_DIR / "validate.py"),
                                   str(candidate)]
                        if original:
                            command += ["--original", str(original)]
                        result = subprocess.run(command, capture_output=True, text=True,
                                                encoding="utf-8", timeout=60)
                        self.assertEqual(result.returncode, expected, result.stdout + result.stderr)
                        if expected:
                            self.assertIn("duplicate a:pPr", result.stdout)

    def check_run_props(self, body, part="ppt/slides/slide1.xml", original=False):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp) / "unpacked"
            path = root / part
            path.parent.mkdir(parents=True)
            content = f'<root xmlns:a="{DML}">{body}</root>'.encode()
            path.write_bytes(content)
            baseline = Path(temp) / "original.pptx"
            if original:
                with zipfile.ZipFile(baseline, "w") as archive:
                    archive.writestr(part, content)
            validator = PPTXSchemaValidator(root, baseline if original else None)
            output = io.StringIO()
            with redirect_stdout(output):
                valid = validator.validate_text_run_properties()
            self.assertEqual(path.read_bytes(), content, "Validation must be read-only")
            return valid, output.getvalue()

    def test_duplicate_fill_in_run_properties_rejected_with_or_without_baseline(self):
        for container in ("rPr", "endParaRPr", "defRPr"):
            for pair in (
                '<a:gradFill/><a:solidFill/>',
                '<a:solidFill/><a:solidFill/>',
                '<a:noFill/><a:solidFill/>',
            ):
                for original in (False, True):
                    with self.subTest(container=container, pair=pair, original=original):
                        valid, message = self.check_run_props(
                            f'<a:{container}>{pair}</a:{container}>',
                            original=original,
                        )
                        self.assertFalse(valid)
                        self.assertIn("duplicate fill child", message)
                        self.assertIn(f"a:{container}", message)

    def test_out_of_order_run_property_children_rejected(self):
        cases = [
            ('<a:rPr><a:effectLst/><a:solidFill/></a:rPr>', "a:solidFill must precede a:effectLst"),
            ('<a:endParaRPr><a:uLnTx/><a:solidFill/></a:endParaRPr>', "a:solidFill must precede a:uLnTx"),
            ('<a:rPr><a:latin typeface="Arial"/><a:solidFill/></a:rPr>', "a:solidFill must precede a:latin"),
            ('<a:defRPr><a:ea typeface="SimHei"/><a:latin typeface="Arial"/></a:defRPr>', "a:latin must precede a:ea"),
        ]
        for body, expected_text in cases:
            with self.subTest(expected=expected_text):
                valid, message = self.check_run_props(body)
                self.assertFalse(valid)
                self.assertIn("out-of-order child", message)
                self.assertIn(expected_text, message)

    def test_valid_iso29500_run_properties_and_non_dml_extensions_allowed(self):
        body = (
            '<a:rPr xmlns:a14="http://schemas.microsoft.com/office/drawing/2010/main">'
            '<a:ln/>'
            '<a:gradFill/>'
            '<a:effectLst/>'
            '<a14:shadow/>'
            '<a:uLnTx/>'
            '<a:uFillTx/>'
            '<a:latin typeface="Arial"/>'
            '<a:ea typeface="SimHei"/>'
            '<a:cs typeface="Arial"/>'
            '<a:extLst/>'
            '</a:rPr>'
        )
        valid, message = self.check_run_props(body)
        self.assertTrue(valid, message)

    def test_minimal_package_cli_rejects_bad_rpr_even_in_original(self):
        from lxml import etree
        from pptx import Presentation
        from pptx.util import Inches

        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            clean = root / "clean.pptx"
            dup_fill = root / "dup_fill.pptx"
            bad_order = root / "bad_order.pptx"
            presentation = Presentation()
            slide = presentation.slides.add_slide(presentation.slide_layouts[6])
            run = slide.shapes.add_textbox(
                Inches(1), Inches(1), Inches(5), Inches(2)
            ).text_frame.paragraphs[0].add_run()
            run.text = "Sample heading"
            presentation.save(clean)

            def mutate(target: Path, children_xml: str) -> None:
                with zipfile.ZipFile(clean) as source, zipfile.ZipFile(target, "w") as out:
                    for item in source.infolist():
                        content = source.read(item.filename)
                        if item.filename == "ppt/slides/slide1.xml":
                            xml = etree.fromstring(content)
                            rpr = xml.find(f".//{{{DML}}}rPr")
                            if rpr is None:
                                r = xml.find(f".//{{{DML}}}r")
                                rpr = etree.Element(f"{{{DML}}}rPr")
                                r.insert(0, rpr)
                            for child in etree.fromstring(f'<wrap xmlns:a="{DML}">{children_xml}</wrap>'):
                                rpr.append(child)
                            content = etree.tostring(xml, xml_declaration=True, encoding="UTF-8")
                        out.writestr(item, content)

            mutate(
                dup_fill,
                '<a:gradFill><a:gsLst/></a:gradFill><a:solidFill><a:srgbClr val="FFFFFF"/></a:solidFill>',
            )
            mutate(
                bad_order,
                '<a:effectLst/><a:solidFill><a:srgbClr val="FFFFFF"/></a:solidFill>',
            )

            for candidate, marker in (
                (dup_fill, "duplicate fill child"),
                (bad_order, "out-of-order child"),
            ):
                for original in (None, clean, candidate):
                    with self.subTest(candidate=candidate.name, original=original):
                        command = [
                            sys.executable, "-B", "-X", "utf8",
                            str(OFFICE_DIR / "validate.py"), str(candidate),
                        ]
                        if original:
                            command += ["--original", str(original)]
                        result = subprocess.run(
                            command, capture_output=True, text=True, encoding="utf-8", timeout=60
                        )
                        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
                        self.assertIn(marker, result.stdout)

    def test_base_schema_path_and_whitespace_repair_on_drawingml(self):
        from helpers.pptx_slide import fatal_slide_errors
        from validators.base import BaseSchemaValidator

        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            theme = root / "ppt" / "theme" / "theme1.xml"
            chart = root / "ppt" / "charts" / "chart1.xml"
            slide = root / "ppt" / "slides" / "slide1.xml"
            word = root / "word" / "document.xml"
            for path in (theme, chart, slide, word):
                path.parent.mkdir(parents=True, exist_ok=True)
            theme.write_text("<a:theme/>", encoding="utf-8")
            chart.write_text("<c:chartSpace/>", encoding="utf-8")
            slide.write_text(
                f'<?xml version="1.0" encoding="UTF-8"?><p:sld xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main" xmlns:a="{DML}"><a:t> spaced </a:t></p:sld>',
                encoding="utf-8",
            )
            word.write_text(
                '<?xml version="1.0" encoding="UTF-8"?><w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:t> spaced </w:t></w:document>',
                encoding="utf-8",
            )
            base = BaseSchemaValidator(root)
            self.assertEqual(base._get_schema_path(theme).name, "dml-main.xsd")
            self.assertEqual(base._get_schema_path(chart).name, "dml-chart.xsd")
            repairs = base.repair_whitespace_preservation()
            self.assertEqual(repairs, 1)
            self.assertNotIn("xml:space", slide.read_text(encoding="utf-8"))
            self.assertIn('xml:space="preserve"', word.read_text(encoding="utf-8"))

        matched = fatal_slide_errors(
            {"Element '{http://schemas.openxmlformats.org/drawingml/2006/main}solidFill': This element is not expected."}
        )
        self.assertEqual(len(matched), 1)
        self.assertIn("fill element", matched[0])


if __name__ == "__main__":
    unittest.main()

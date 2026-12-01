from __future__ import annotations

import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch


SKILL_ROOT = Path(__file__).resolve().parents[2]
SCRIPTS_DIR = SKILL_ROOT / "scripts" / "template"
sys.path.insert(0, str(SCRIPTS_DIR))

import install_normal_template as installer
import word_template_formatter as formatter


class ProfilePresetTests(unittest.TestCase):
    def test_all_ten_profiles_are_registered_and_parseable(self):
        profiles = set((SKILL_ROOT / "assets" / "template").glob("*.style-profile.json"))
        self.assertEqual(len(formatter.PRESET_PATHS), 10)
        self.assertEqual(profiles, {p["profile"] for p in formatter.PRESET_PATHS.values()})
        for name, paths in formatter.PRESET_PATHS.items():
            with self.subTest(preset=name):
                with tempfile.TemporaryDirectory() as directory:
                    input_path = Path(directory) / "input.docx"
                    input_path.touch()
                    args = formatter.build_parser().parse_args(
                        ["apply", "--input", str(input_path), "--preset", name]
                    )
                self.assertEqual(args.preset, name)
                if name not in {"tongyong-moren", "jishu-zongjie", "gongzuo-zongjie", "qiye-shenbao"}:
                    self.assertEqual(paths["profile"].name, f"{name}.style-profile.json")
        for alias, canonical in formatter.PRESET_ALIASES.items():
            self.assertEqual(formatter.preset_arg(alias), canonical)

    def test_bundled_fonts_are_explicit_black(self):
        for paths in formatter.PRESET_PATHS.values():
            profile = formatter.load_profile(paths["profile"])
            for entry in profile["styles"]:
                if "font" in entry:
                    with self.subTest(profile=paths["profile"].name, style=entry["name"]):
                        self.assertEqual(entry["font"]["color_value"], 0)
                        self.assertEqual(entry["font"]["color_hex"], "#000000")

    def test_profile_color_is_applied_without_forcing_black(self):
        for color, hex_color in [(0, "#000000"), (0x563412, "#123456"), (-16777216, None)]:
            with self.subTest(color=color):
                style = SimpleNamespace(Font=SimpleNamespace(Color=999))
                with patch.object(formatter, "ensure_profile_style", return_value=style):
                    formatter.apply_profile_style(None, {
                        "name": "Colored", "type": "character",
                        "font": {"color_value": color, "color_hex": hex_color},
                    })
                self.assertEqual(style.Font.Color, color)

    def test_absent_color_preserves_existing_font(self):
        style = SimpleNamespace(Font=SimpleNamespace(Color=123))
        with patch.object(formatter, "ensure_profile_style", return_value=style):
            formatter.apply_profile_style(None, {"name": "Existing", "font": {}})
        self.assertEqual(style.Font.Color, 123)

    def test_color_failure_or_silent_rejection_raises(self):
        class RejectingFont:
            @property
            def Color(self):
                return 999

            @Color.setter
            def Color(self, value):
                raise OSError("color write rejected")

        class IgnoringFont(RejectingFont):
            @RejectingFont.Color.setter
            def Color(self, value):
                pass

        entry = {"name": "Colored", "font": {"color_value": 0}}
        for font in (RejectingFont(), IgnoringFont()):
            with self.subTest(font=type(font).__name__):
                with patch.object(formatter, "ensure_profile_style",
                                  return_value=SimpleNamespace(Font=font)):
                    with self.assertRaisesRegex(RuntimeError, "Failed to apply font color.*Colored"):
                        formatter.apply_profile_style(None, entry)
        with patch.object(formatter, "ensure_profile_style", return_value=None):
            with self.assertRaisesRegex(RuntimeError, "Cannot apply font color"):
                formatter.apply_profile_style(None, entry)

    def test_profile_only_apply_materializes_with_profile_stem(self):
        with tempfile.TemporaryDirectory() as directory:
            input_path = Path(directory) / "input.docx"
            input_path.touch()
            profile_path = formatter.PRESET_PATHS["funding-usage-report"]["profile"]
            args = formatter.build_parser().parse_args([
                "apply", "--input", str(input_path), "--profile", str(profile_path),
                "--allow-template-style-import",
            ])
            self.assertIsNone(args.preset)
            target = MagicMock()
            # Stop immediately after materialization is requested; never start Word.
            with patch.object(formatter, "word_application") as word, \
                 patch.object(formatter, "open_document", return_value=target), \
                 patch.object(formatter, "materialize_template_from_profile",
                              side_effect=RuntimeError("materialization reached")) as materialize:
                with self.assertRaisesRegex(RuntimeError, "materialization reached"):
                    formatter.apply_command(args)
                materialize.assert_called_once_with(
                    word.return_value.__enter__.return_value,
                    formatter.load_profile(profile_path), profile_path.stem,
                )
                target.Close.assert_called_once_with(False)

    def test_installer_default_is_independent_of_export_default(self):
        self.assertEqual(formatter.DEFAULT_PRESET, "tongyong-moren")
        self.assertEqual(installer.build_parser().parse_args([]).template,
                         formatter.PRESET_PATHS["qiye-shenbao"]["template"])
        self.assertEqual(installer.build_parser().parse_args(["--template", "custom.docx"]).template,
                         Path("custom.docx"))
        with patch.object(Path, "exists", return_value=True):
            self.assertEqual(formatter.resolve_template_path(None, None),
                             formatter.MASTER_TEMPLATE_PATH.resolve())
            self.assertEqual(formatter.resolve_template_path(Path("custom.docx"), None),
                             Path("custom.docx").resolve())

    def test_automatic_default_materializes_general_profile(self):
        with tempfile.TemporaryDirectory() as directory:
            input_path = Path(directory) / "input.docx"
            input_path.touch()
            args = formatter.build_parser().parse_args([
                "apply", "--input", str(input_path), "--allow-template-style-import",
            ])
            paths = dict(formatter.PRESET_PATHS[formatter.DEFAULT_PRESET])
            paths["template"] = Path(directory) / "absent-template.docx"
            target = MagicMock()
            with patch.dict(formatter.PRESET_PATHS, {formatter.DEFAULT_PRESET: paths}), \
                 patch.object(formatter, "word_application") as word, \
                 patch.object(formatter, "open_document", return_value=target), \
                 patch.object(formatter, "materialize_template_from_profile",
                              side_effect=RuntimeError("materialization reached")) as materialize:
                with self.assertRaisesRegex(RuntimeError, "materialization reached"):
                    formatter.apply_command(args)
                materialize.assert_called_once_with(
                    word.return_value.__enter__.return_value,
                    formatter.load_profile(paths["profile"]), "tongyong-moren",
                )

    def test_powershell_preset_resolver_matches_python(self):
        shell = shutil.which("pwsh") or shutil.which("powershell")
        if not shell:
            self.skipTest("PowerShell unavailable")
        script_path = str(SCRIPTS_DIR / "export_markdown_to_word.ps1").replace("'", "''")
        # Evaluate only the resolver function, never the wrapper's Word operations.
        command = """
$tokens = $null; $errors = $null
$ast = [System.Management.Automation.Language.Parser]::ParseFile('__PATH__', [ref]$tokens, [ref]$errors)
if ($errors.Count) { throw ($errors | Out-String) }
$function = $ast.Find({param($node) $node -is [System.Management.Automation.Language.FunctionDefinitionAst] -and $node.Name -eq 'Resolve-PresetName'}, $true)
Invoke-Expression $function.Extent.Text
$names = '__NAMES__'.Split(',')
@($names | ForEach-Object { Resolve-PresetName $_ }) | ConvertTo-Json -Compress
try { Resolve-PresetName 'unknown-preset'; exit 2 } catch { }
exit 0
""".replace("__PATH__", script_path).replace(
            "__NAMES__", ",".join([*formatter.PRESET_PATHS, *formatter.PRESET_ALIASES])
        )
        result = subprocess.run([shell, "-NoProfile", "-NonInteractive", "-Command", command],
                                capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout),
                         [*formatter.PRESET_PATHS, *formatter.PRESET_ALIASES.values()])

    def test_apply_styles_preserves_full_and_majority_body_emphasis(self):
        class FakeCollection:
            def __init__(self, items):
                self._items = items

            @property
            def Count(self):
                return len(self._items)

            def __call__(self, index):
                return self._items[index - 1]

        class FakeStyle:
            def __init__(self, name, *, bold=False, italic=False, built_in=True):
                self.NameLocal = name
                self.Name = name
                self.BuiltIn = built_in
                self.Type = 1
                self.Font = SimpleNamespace(Bold=bold, Italic=italic)

        class FakeDoc:
            def __init__(self, paragraphs, styles):
                self._styles = styles
                self._chars = []
                self._paragraphs = []
                cursor = 0
                for text, style_name, bold_mask, italic_mask in paragraphs:
                    start = cursor
                    for idx, ch in enumerate(text):
                        self._chars.append({
                            "ch": ch,
                            "Bold": bool(bold_mask[idx]),
                            "Italic": bool(italic_mask[idx]),
                        })
                    self._chars.append({"ch": "\r", "Bold": False, "Italic": False})
                    cursor += len(text) + 1
                    self._paragraphs.append(FakeParagraph(self, start, cursor, styles[style_name]))
                self.Paragraphs = FakeCollection(self._paragraphs)

            def Styles(self, name):
                return self._styles[name]

            def Range(self, start, end):
                return FakeRange(self, start, end)

        class FakeFind:
            def __init__(self, rng):
                self._rng = rng
                self.ClearFormatting()

            def ClearFormatting(self):
                self.Text = ""
                self.Forward = True
                self.Wrap = 0
                self.Format = False
                self.Font = SimpleNamespace(Bold=None, Italic=None)

            def Execute(self):
                attr = "Bold" if self.Font.Bold else ("Italic" if self.Font.Italic else None)
                if not attr:
                    return False
                chars = self._rng._doc._chars
                pos = self._rng.Start
                limit = len(chars)
                while pos < limit and not chars[pos][attr]:
                    pos += 1
                if pos >= limit:
                    return False
                end = pos
                while end < limit and chars[end][attr]:
                    end += 1
                self._rng.Start = pos
                self._rng.End = end
                return True

        class FakeFontProxy:
            def __init__(self, rng):
                self._rng = rng

            def _get(self, attr):
                vals = [self._rng._doc._chars[i][attr] for i in range(self._rng.Start, self._rng.End)]
                if not vals:
                    return 0
                if all(vals):
                    return -1
                if not any(vals):
                    return 0
                return formatter.WORD_UNDEFINED

            def _set(self, attr, value):
                for i in range(self._rng.Start, self._rng.End):
                    self._rng._doc._chars[i][attr] = bool(value)

            @property
            def Bold(self):
                return self._get("Bold")

            @Bold.setter
            def Bold(self, value):
                self._set("Bold", value)

            @property
            def Italic(self):
                return self._get("Italic")

            @Italic.setter
            def Italic(self, value):
                self._set("Italic", value)

        class FakeRange:
            def __init__(self, doc, start, end, paragraph=None):
                self._doc = doc
                self.Start = start
                self.End = end
                self._paragraph = paragraph
                self.Tables = SimpleNamespace(Count=0)
                self.ListFormat = SimpleNamespace(ListType=0)

            @property
            def Text(self):
                return "".join(self._doc._chars[i]["ch"] for i in range(self.Start, self.End))

            @property
            def Font(self):
                return FakeFontProxy(self)

            @property
            def Find(self):
                return FakeFind(self)

            @property
            def Style(self):
                return self._paragraph._style if self._paragraph else None

            @Style.setter
            def Style(self, target_name):
                if not self._paragraph:
                    return
                # Simulate Word's >=50% direct character format reset rule.
                content_end = self.End - 1
                length = max(1, content_end - self.Start)
                for attr in ("Bold", "Italic"):
                    marked = sum(1 for i in range(self.Start, content_end) if self._doc._chars[i][attr])
                    if marked * 2 >= length:
                        for i in range(self.Start, content_end):
                            self._doc._chars[i][attr] = False
                self._paragraph._style = self._doc.Styles(target_name)

            def ClearCharacterDirectFormatting(self):
                for i in range(self.Start, self.End):
                    self._doc._chars[i]["Bold"] = False
                    self._doc._chars[i]["Italic"] = False

            def ClearParagraphDirectFormatting(self):
                pass

        class FakeParagraph:
            def __init__(self, doc, start, end, style):
                self._style = style
                self.OutlineLevel = 10
                self.Range = FakeRange(doc, start, end, self)

        styles = {
            "Body Text": FakeStyle("Body Text", bold=False, italic=False),
            "Bold Legacy": FakeStyle("Bold Legacy", bold=True, italic=False, built_in=True),
            "Master Body": FakeStyle("Master Body", bold=False, italic=False, built_in=False),
        }
        # P0: 100% bold; P1: 100% italic; P2: >50% bold; P3: <50% bold; P4: inherited from bold style.
        fixtures = [
            ("回复说明：", "Body Text", [1, 1, 1, 1, 1], [0, 0, 0, 0, 0]),
            ("斜体备注", "Body Text", [0, 0, 0, 0], [1, 1, 1, 1]),
            ("加粗占多数正文尾", "Body Text", [1, 1, 1, 1, 1, 0, 0, 0], [0] * 8),
            ("前缀正文很长不超半", "Body Text", [1, 1, 0, 0, 0, 0, 0, 0, 0], [0] * 9),
            ("旧粗样式", "Bold Legacy", [1, 1, 1, 1], [0, 0, 0, 0]),
        ]
        doc = FakeDoc(fixtures, styles)
        style_map = {
            "title": None,
            "body": "Master Body",
            "headings": {},
            "body_like_names": {"body text", "bold legacy", "master body"},
            "special_names": set(),
        }
        stats = formatter.apply_styles_to_document(doc, style_map, title_mode="skip", clear_direct=False)
        self.assertEqual(stats["body_paragraphs"], 5)
        self.assertEqual([doc._chars[i]["Bold"] for i in range(0, 5)], [True] * 5)
        p1 = doc._paragraphs[1].Range
        self.assertEqual([doc._chars[i]["Italic"] for i in range(p1.Start, p1.End - 1)], [True] * 4)
        p2 = doc._paragraphs[2].Range
        self.assertEqual([doc._chars[i]["Bold"] for i in range(p2.Start, p2.End - 1)], [True] * 5 + [False] * 3)
        p3 = doc._paragraphs[3].Range
        self.assertEqual([doc._chars[i]["Bold"] for i in range(p3.Start, p3.End - 1)], [True] * 2 + [False] * 7)
        # Inherited bold from Bold Legacy style must not be forced back as direct bold.
        p4 = doc._paragraphs[4].Range
        self.assertEqual([doc._chars[i]["Bold"] for i in range(p4.Start, p4.End - 1)], [False] * 4)

        # When clear_direct=True, direct emphasis must stay cleared.
        doc_clear = FakeDoc(fixtures[:3], styles)
        formatter.apply_styles_to_document(doc_clear, style_map, title_mode="skip", clear_direct=True)
        self.assertTrue(all(not c["Bold"] and not c["Italic"] for c in doc_clear._chars))


if __name__ == "__main__":
    unittest.main()

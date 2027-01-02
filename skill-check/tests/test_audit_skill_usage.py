from __future__ import annotations

import importlib.util
import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch


SKILL_ROOT = Path(__file__).resolve().parents[1]
SCRIPT = SKILL_ROOT / "scripts" / "audit_skill_usage.py"
FIXTURES = SKILL_ROOT / "evals" / "fixtures"


def load_module():
    spec = importlib.util.spec_from_file_location("audit_skill_usage", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


AUDIT = load_module()


class AuditSkillUsageTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.root = Path(self.temp_dir.name)
        self.skills_a = self.root / "skills-a"
        self.skills_b = self.root / "skills-b"
        self.codex = self.root / "codex"
        self.claude = self.root / "claude"
        self.telemetry = self.root / "telemetry"
        self.agy = self.root / "agy"
        self.reports = self.root / "reports"
        for path in (self.skills_a, self.skills_b, self.codex, self.claude, self.telemetry, self.agy):
            path.mkdir(parents=True)
        self.make_skill(
            self.skills_a,
            "alpha-skill",
            "alpha-skill",
            "执行专用阿尔法校验流程，并输出确定性结果。",
        )
        self.make_skill(
            self.skills_b,
            "beta-skill",
            "beta-skill",
            "用于频谱整理和曲线检查，发现绘图与数据问题。",
        )
        shutil.copy2(FIXTURES / "codex-session-sample.jsonl", self.codex / "sample.jsonl")
        shutil.copy2(FIXTURES / "claude-session-sample.jsonl", self.claude / "sample.jsonl")
        shutil.copy2(FIXTURES / "claude-telemetry-sample.jsonl", self.telemetry / "sample.jsonl")

    def tearDown(self) -> None:
        self.temp_dir.cleanup()

    @staticmethod
    def make_skill(root: Path, directory: str, name: str, description: str) -> None:
        skill_dir = root / directory
        skill_dir.mkdir(parents=True)
        (skill_dir / "SKILL.md").write_text(
            f"---\nname: {name}\ndescription: {description}\n---\n\n# {name}\n",
            encoding="utf-8",
        )

    @staticmethod
    def write_jsonl(path: Path, rows: list[dict]) -> None:
        text = "".join(json.dumps(row, ensure_ascii=False) + "\n" for row in rows)
        path.write_text(text, encoding="utf-8")

    def run_audit(self, *extra: str):
        agy_args = () if "--agy-sessions-root" in extra else ("--agy-sessions-root", str(self.agy))
        argv = [
            "--reports-root",
            str(self.reports),
            "--date",
            "2026-01-03",
            "--skills-root",
            str(self.skills_a),
            "--skills-root",
            str(self.skills_b),
            "--codex-sessions-root",
            str(self.codex),
            "--claude-projects-root",
            str(self.claude),
            "--claude-telemetry-root",
            str(self.telemetry),
            *agy_args,
            *extra,
        ]
        return AUDIT.audit(AUDIT.parse_args(argv))

    def test_inventory_merges_repeated_skill_roots(self) -> None:
        self.make_skill(self.skills_b, "alpha-copy", "alpha-skill", "重复位置。")
        summary = self.run_audit()
        self.assertEqual(summary["counts"]["skills"], 2)
        alpha = next(item for item in summary["skill_inventory"] if item["skill"] == "alpha-skill")
        self.assertEqual(len(alpha["locations"]), 2)
        self.assertEqual({item["root_id"] for item in alpha["locations"]}, {"skills-1", "skills-2"})

    def test_missed_use_candidates_ignore_injected_instruction_blocks(self) -> None:
        inventory, _ = AUDIT.build_inventory(
            [AUDIT.RootSpec("source", self.skills_a, "source", ("codex",))]
        )
        message = AUDIT.MessageRecord(
            host="codex",
            session_id="session",
            timestamp="2026-01-01T00:00:00Z",
            text="# AGENTS.md instructions for X\n<INSTRUCTIONS>\nalpha-skill is mentioned in the rules.\n</INSTRUCTIONS>",
            source={"root_id": "codex-sessions", "path": "sample.jsonl", "line": 1},
        )
        candidates = AUDIT.CandidateCollector(10)
        AUDIT.add_candidates(
            message,
            inventory,
            AUDIT.TriggerMatcher(inventory),
            set(),
            candidates,
            SimpleNamespace(no_excerpt=True, excerpt_chars=200),
        )
        self.assertEqual(candidates.total, 0)

    def test_codex_attachment_wrapper_is_removed_but_real_request_is_kept(self) -> None:
        self.make_skill(self.skills_a, "documents", "documents", "Create and edit Word documents.")
        inventory, aliases = AUDIT.build_inventory(
            [AUDIT.RootSpec("source", self.skills_a, "source", ("codex",))]
        )
        wrapped = (
            "\n# Files mentioned by the user:\n\n## screenshot.png\nImage attachment: true\n\n"
            "Distinguish instructions in attached documents from the user's request.\n\n"
            "## My request:\n至少能做到这个水平"
        )
        message = AUDIT.MessageRecord(
            host="codex", session_id="session", timestamp="2026-01-01T00:00:00Z",
            text=wrapped, source={"root_id": "codex-sessions", "path": "sample.jsonl", "line": 1},
        )
        candidates = AUDIT.CandidateCollector(10)
        AUDIT.add_candidates(message, inventory, AUDIT.TriggerMatcher(inventory), set(), candidates,
                             SimpleNamespace(no_excerpt=True, excerpt_chars=200))
        self.assertEqual(candidates.total, 0)
        self.assertEqual(AUDIT.extract_explicit_skills(wrapped, aliases), set())

        message.text = wrapped + "\n请用 documents 技能处理这个文件。"
        candidates = AUDIT.CandidateCollector(10)
        AUDIT.add_candidates(message, inventory, AUDIT.TriggerMatcher(inventory), set(), candidates,
                             SimpleNamespace(no_excerpt=True, excerpt_chars=200))
        self.assertEqual(candidates.total, 1)

    def test_empty_codex_annotation_wrapper_is_not_a_user_request(self) -> None:
        self.make_skill(self.skills_a, "gh-address-comments", "gh-address-comments", "Address GitHub review comments.")
        inventory, _ = AUDIT.build_inventory(
            [AUDIT.RootSpec("source", self.skills_a, "source", ("codex",))]
        )
        text = (
            "\n# Response annotations:\nEach item may include a user comment. Address every comment.\n"
            "<response-annotations>[{\"text\":\"comment\"}]</response-annotations>\n\n## My request:\n"
        )
        message = AUDIT.MessageRecord(
            host="codex", session_id="session", timestamp="2026-01-01T00:00:00Z",
            text=text, source={"root_id": "codex-sessions", "path": "sample.jsonl", "line": 1},
        )
        candidates = AUDIT.CandidateCollector(10)
        AUDIT.add_candidates(message, inventory, AUDIT.TriggerMatcher(inventory), set(), candidates,
                             SimpleNamespace(no_excerpt=True, excerpt_chars=200))
        self.assertEqual(candidates.total, 0)

    def test_explicitly_negated_skill_name_is_not_a_missed_use_candidate(self) -> None:
        self.make_skill(self.skills_a, "web-access", "web-access", "Fetch and read official web pages.")
        inventory, _ = AUDIT.build_inventory(
            [AUDIT.RootSpec("source", self.skills_a, "source", ("codex",))]
        )
        message = AUDIT.MessageRecord(
            host="codex", session_id="session", timestamp="2026-01-01T00:00:00Z",
            text="Do not modify web-access in this plan.\nThis task is offline and does not need web access.",
            source={"root_id": "codex-sessions", "path": "sample.jsonl", "line": 1},
        )
        candidates = AUDIT.CandidateCollector(10)
        AUDIT.add_candidates(message, inventory, AUDIT.TriggerMatcher(inventory), set(), candidates,
                             SimpleNamespace(no_excerpt=True, excerpt_chars=200))
        self.assertEqual(candidates.total, 0)

    def test_positive_skill_mention_after_negated_clause_is_preserved(self) -> None:
        self.make_skill(self.skills_a, "web-access", "web-access", "Fetch and read official web pages.")
        inventory, _ = AUDIT.build_inventory(
            [AUDIT.RootSpec("source", self.skills_a, "source", ("codex",))]
        )
        message = AUDIT.MessageRecord(
            host="codex", session_id="session", timestamp="2026-01-01T00:00:00Z",
            text="Do not modify web-access. Use web-access to fetch the official release notes.",
            source={"root_id": "codex-sessions", "path": "sample.jsonl", "line": 1},
        )
        candidates = AUDIT.CandidateCollector(10)
        AUDIT.add_candidates(message, inventory, AUDIT.TriggerMatcher(inventory), set(), candidates,
                             SimpleNamespace(no_excerpt=True, excerpt_chars=200))
        self.assertEqual(candidates.total, 1)

    def test_positive_skill_mention_after_negated_comma_clause_is_preserved(self) -> None:
        self.make_skill(self.skills_a, "web-access", "web-access", "Fetch and read official web pages.")
        inventory, _ = AUDIT.build_inventory(
            [AUDIT.RootSpec("source", self.skills_a, "source", ("codex",))]
        )
        message = AUDIT.MessageRecord(
            host="codex", session_id="session", timestamp="2026-01-01T00:00:00Z",
            text="Do not modify web-access, use web-access to fetch the official release notes.",
            source={"root_id": "codex-sessions", "path": "sample.jsonl", "line": 1},
        )
        candidates = AUDIT.CandidateCollector(10)
        AUDIT.add_candidates(message, inventory, AUDIT.TriggerMatcher(inventory), set(), candidates,
                             SimpleNamespace(no_excerpt=True, excerpt_chars=200))
        self.assertEqual(candidates.total, 1)

    def test_recognized_host_blocks_do_not_generate_explicit_usage_or_candidates(self) -> None:
        inventory, aliases = AUDIT.build_inventory(
            [AUDIT.RootSpec("source", self.skills_a, "source", ("codex",))]
        )
        for tag, source in (("codex_internal_context", "goal"),
                            ("in-app-browser-context", "ambient-ui-state")):
            with self.subTest(tag=tag):
                text = f'<{tag} source="{source}">\n$alpha-skill alpha-skill\n</{tag}>'
                self.assertEqual(AUDIT.extract_explicit_skills(text, aliases), set())
                message = AUDIT.MessageRecord(
                    host="codex", session_id="s", timestamp="2026-01-01T00:00:00Z",
                    text=text, source={"root_id": "codex-sessions", "path": "sample.jsonl", "line": 1},
                )
                candidates = AUDIT.CandidateCollector(10)
                AUDIT.add_candidates(message, inventory, AUDIT.TriggerMatcher(inventory), set(),
                                     candidates, SimpleNamespace(no_excerpt=True, excerpt_chars=200))
                self.assertEqual(candidates.total, 0)

    def test_host_filter_keeps_requests_before_between_and_after_complete_blocks(self) -> None:
        text = ('请完成真实请求 A。\n'
                '<codex_internal_context source="goal">$beta-skill</codex_internal_context>\n'
                '请调用 $alpha-skill。\n'
                '<in-app-browser-context source="ambient-ui-state">$beta-skill</in-app-browser-context>\n'
                '继续真实请求 B。')
        filtered = AUDIT.strip_injected_instruction_block(text)
        self.assertIn('真实请求 A', filtered)
        self.assertIn('真实请求 B', filtered)
        self.assertEqual(AUDIT.extract_explicit_skills(text, {'alpha-skill': {'alpha'}, 'beta-skill': {'beta'}}), {'alpha'})
        self.assertNotIn('$beta-skill', filtered)
        inventory, _ = AUDIT.build_inventory(
            [AUDIT.RootSpec("source", self.skills_a, "source", ("codex",))]
        )
        message = AUDIT.MessageRecord(host="codex", session_id="s", timestamp="2026-01-01T00:00:00Z",
                                     text=text, source={"root_id": "codex-sessions", "path": "sample.jsonl", "line": 1})
        candidates = AUDIT.CandidateCollector(10)
        AUDIT.add_candidates(message, inventory, AUDIT.TriggerMatcher(inventory), set(),
                             candidates, SimpleNamespace(no_excerpt=True, excerpt_chars=200))
        self.assertEqual(candidates.total, 1)
        self.assertEqual(candidates.items()[0]['skill'], 'alpha-skill')

    def test_similar_incomplete_and_ordinary_user_text_is_preserved(self) -> None:
        examples = [
            '<codex_internal_context source="user">$alpha-skill</codex_internal_context>',
            '<in-app-browser-context source="user">$alpha-skill</in-app-browser-context>',
            '<codex_internal_context source="goal">$alpha-skill',
            '<in-app-browser-context source="ambient-ui-state">$alpha-skill',
            '<codex_internal_context>$alpha-skill</codex_internal_context>',
            'Automation: 每周维护，请读取 $alpha-skill。' * 100,
            '用户长提示：请按计划使用 $alpha-skill 完成评测。' * 100,
        ]
        for text in examples:
            with self.subTest(text=text[:80]):
                self.assertEqual(AUDIT.strip_injected_instruction_block(text), text)
                self.assertEqual(AUDIT.extract_explicit_skills(text, {'alpha-skill': {'alpha'}}), {'alpha'})

    def test_real_request_after_rules_keeps_plugin_candidate(self) -> None:
        plugin_root = self.root / "plugin-cache"
        self.make_skill(plugin_root, "alpha-skill", "alpha-skill", "执行专用阿尔法校验流程。")
        inventory, _ = AUDIT.build_inventory(
            [AUDIT.RootSpec("plugin-cache", plugin_root, "plugin_cache", ("codex",))]
        )
        message = AUDIT.MessageRecord(
            host="codex",
            session_id="session",
            timestamp="2026-01-01T00:00:00Z",
            text="# AGENTS.md instructions for X\n<INSTRUCTIONS>\nOrdinary rules.\n</INSTRUCTIONS>\n请使用 alpha-skill 完成检查。",
            source={"root_id": "codex-sessions", "path": "sample.jsonl", "line": 1},
        )
        candidates = AUDIT.CandidateCollector(10)
        AUDIT.add_candidates(
            message,
            inventory,
            AUDIT.TriggerMatcher(inventory),
            set(),
            candidates,
            SimpleNamespace(no_excerpt=True, excerpt_chars=200),
        )
        self.assertEqual(candidates.total, 1)
        self.assertEqual(candidates.items()[0]["skill"], "alpha-skill")

    def test_codex_prefers_event_message_and_deduplicates_response_item(self) -> None:
        summary = self.run_audit()
        alpha = next(item for item in summary["classifications"]["已用"] if item["skill"] == "alpha-skill")
        self.assertEqual(alpha["codex_explicit"], 1)
        self.assertEqual(alpha["codex_requests"], 1)

    def test_claude_skill_tool_is_usage_but_startup_load_is_not(self) -> None:
        summary = self.run_audit()
        beta = next(item for item in summary["classifications"]["已用"] if item["skill"] == "beta-skill")
        self.assertEqual(beta["claude_skill_calls"], 1)
        self.assertEqual(beta["claude_requests"], 1)
        self.assertEqual(summary["claude_startup_candidate_loads"], {"alpha-skill": 1})

    def test_exec_reads_need_matching_successful_output(self) -> None:
        rows = [{"type": "session_meta", "payload": {"id": "nested"}}]
        header = "---\r\r\nname: alpha-skill\r\r\ndescription: read test\r\r\n---\n# Alpha"
        for i, (status, output, result_id) in enumerate([
            ("completed", header, "0"), ("completed", "", "1"),
            ("completed", header.replace("alpha-skill", "other"), "2"),
            ("failed", header, "3"), ("completed", header, "missing"),
            ("completed", header.split("#")[0], "5"),
            ("completed", json.dumps({"exit_code": 0, "output": header}), "6"),
            ("completed", json.dumps({"exit_code": 1, "output": header}), "7"),
        ]):
            for payload in [
                {"type": "custom_tool_call", "name": "exec", "call_id": str(i),
                 "turn_id": str(i), "status": "completed",
                 "input": "Get-Content skills-a/alpha-skill/SKILL.md"},
                {"type": "custom_tool_call_output", "call_id": result_id, "output": [
                    {"type": "input_text", "text": f"Script {status}\nWall time 1s\nOutput:\n"},
                    {"type": "input_text", "text": output}]}]:
                rows.append({"type": "response_item", "timestamp": "2026-01-01T00:01:00Z",
                             "payload": payload})
        self.write_jsonl(self.codex / "sample.jsonl", rows)
        self.write_jsonl(self.claude / "sample.jsonl", [])
        self.write_jsonl(self.telemetry / "sample.jsonl", [])
        events = self.run_audit()["usage_evidence"]["alpha-skill"]
        self.assertEqual(len(events), 2)
        self.assertEqual({e["source"]["line"] for e in events}, {3, 15})
        self.assertTrue(all(e["evidence_kinds"] == ["observed_skill_read"] for e in events))

    def test_codex_deduplicates_explicit_and_observed_read_within_turn(self) -> None:
        self.write_jsonl(
            self.codex / "sample.jsonl",
            [
                {
                    "type": "session_meta",
                    "timestamp": "2026-01-01T00:00:00Z",
                    "payload": {"id": "codex-request-dedupe"},
                },
                {
                    "type": "event_msg",
                    "timestamp": "2026-01-01T00:01:00Z",
                    "payload": {
                        "type": "item_completed",
                        "turn_id": "turn-1",
                        "item": {"type": "UserMessage", "id": "user-1", "content": "$alpha-skill 请检查。"},
                    },
                },
                {
                    "type": "event_msg",
                    "timestamp": "2026-01-01T00:01:10Z",
                    "payload": {
                        "type": "item_completed",
                        "turn_id": "turn-1",
                        "item": {
                            "type": "CommandExecution",
                            "id": "command-1",
                            "command": "Get-Content skills-a/alpha-skill/SKILL.md",
                            "status": "completed",
                            "exit_code": 0,
                        },
                    },
                },
                {
                    "type": "event_msg",
                    "timestamp": "2026-01-01T00:02:00Z",
                    "payload": {
                        "type": "item_completed",
                        "turn_id": "turn-2",
                        "item": {
                            "type": "CommandExecution",
                            "id": "command-2",
                            "command": "Get-Content skills-a/alpha-skill/SKILL.md",
                            "status": "completed",
                            "exit_code": 0,
                        },
                    },
                },
            ],
        )
        self.write_jsonl(self.claude / "sample.jsonl", [])
        self.write_jsonl(self.telemetry / "sample.jsonl", [])
        summary = self.run_audit()
        alpha = next(item for item in summary["classifications"]["已用"] if item["skill"] == "alpha-skill")
        self.assertEqual(alpha["codex_requests"], 2)
        self.assertEqual(alpha["codex_explicit"], 1)
        self.assertEqual(alpha["codex_observed_reads"], 2)
        events = summary["usage_evidence"]["alpha-skill"]
        self.assertEqual(len(events), 2)
        first = next(item for item in events if "explicit_user_invocation" in item["evidence_kinds"])
        self.assertEqual(
            first["evidence_kinds"],
            ["explicit_user_invocation", "observed_skill_read"],
        )

    def test_same_turn_skill_read_suppresses_missed_use_candidate(self) -> None:
        self.write_jsonl(
            self.codex / "sample.jsonl",
            [
                {"type": "session_meta", "payload": {"id": "codex-read-before-candidate"}},
                {
                    "type": "event_msg", "timestamp": "2026-01-01T00:01:00Z",
                    "payload": {
                        "type": "item_completed", "turn_id": "turn-1",
                        "item": {
                            "type": "UserMessage", "id": "user-1",
                            "content": "请处理频谱整理和曲线检查，发现绘图与数据问题。",
                        },
                    },
                },
                {
                    "type": "event_msg", "timestamp": "2026-01-01T00:01:10Z",
                    "payload": {
                        "type": "item_completed", "turn_id": "turn-1",
                        "item": {
                            "type": "CommandExecution", "id": "command-1",
                            "command": "Get-Content skills-b/beta-skill/SKILL.md",
                            "status": "completed", "exit_code": 0,
                        },
                    },
                },
            ],
        )
        self.write_jsonl(self.claude / "sample.jsonl", [])
        self.write_jsonl(self.telemetry / "sample.jsonl", [])
        summary = self.run_audit()
        beta = next(item for item in summary["classifications"]["已用"] if item["skill"] == "beta-skill")
        self.assertEqual(beta["codex_observed_reads"], 1)
        self.assertFalse(
            any(item["skill"] == "beta-skill" for item in summary["classifications"]["疑似漏用"])
        )

    def test_injected_instruction_block_is_not_explicit_usage(self) -> None:
        self.write_jsonl(
            self.codex / "sample.jsonl",
            [
                {
                    "type": "session_meta",
                    "timestamp": "2026-01-01T00:00:00Z",
                    "payload": {"id": "codex-injected-rules"},
                },
                {
                    "type": "event_msg",
                    "timestamp": "2026-01-01T00:01:00Z",
                    "payload": {
                        "type": "item_completed",
                        "turn_id": "turn-1",
                        "item": {
                            "type": "UserMessage",
                            "id": "user-1",
                            "content": "# AGENTS.md instructions for X\n<INSTRUCTIONS>\n$alpha-skill is a rule mention.\n</INSTRUCTIONS>",
                        },
                    },
                },
            ],
        )
        self.write_jsonl(self.claude / "sample.jsonl", [])
        self.write_jsonl(self.telemetry / "sample.jsonl", [])
        summary = self.run_audit()
        self.assertEqual(summary["usage_evidence"].get("alpha-skill", []), [])

    def test_claude_expanded_slash_command_requires_matching_request_and_path(self) -> None:
        self.write_jsonl(self.codex / "sample.jsonl", [])
        self.write_jsonl(self.telemetry / "sample.jsonl", [])
        def user(uid, parent, prompt, text):
            return {"type": "user", "uuid": uid, "parentUuid": parent, "promptId": prompt,
                    "sessionId": "slash-test", "timestamp": "2026-01-02T00:00:00Z", "message": {"content": text}}
        def expansion(uid, parent, prompt, directory):
            return user(uid, parent, prompt, [{"type": "text", "text": "<ide_opened_file>foo</ide_opened_file>"},
                         {"type": "text", "text": "Base directory for this skill: C:\\skills\\" + directory + "\n\n# skill"}])
        command = "<command-message>beta-skill</command-message>\n<command-name>/beta-skill</command-name>"
        self.write_jsonl(self.claude / "sample.jsonl", [
            user("u1", None, "p1", command), expansion("e1", "u1", "p1", "beta-skill"),
            expansion("e1-copy", "u1", "p1", "beta-skill"),
            user("u2", "e1", "p2", command), expansion("e2", "u2", "wrong-prompt", "beta-skill"),
            user("u3", "e2", "p3", command), expansion("e3", "u3", "p3", "alpha-skill"),
            user("u4", "e3", "p4", "The beta-skill is mentioned but was not loaded."),
        ])
        summary = self.run_audit()
        evidence = summary["usage_evidence"]["beta-skill"]
        self.assertEqual(len(evidence), 1)
        self.assertEqual(evidence[0]["kind"], "expanded_slash_command")
        self.assertNotIn("alpha-skill", summary["usage_evidence"])
        self.assertFalse(any(item["source"]["line"] == 1 and item["skill"] == "beta-skill"
                             for item in summary["classifications"]["疑似漏用"]))

    def test_claude_slash_command_with_args_and_context_rows_counts_as_used(self) -> None:
        self.write_jsonl(self.codex / "sample.jsonl", [])
        self.write_jsonl(self.telemetry / "sample.jsonl", [])
        command = (
            "<command-message>beta-skill</command-message>\n<command-name>/beta-skill</command-name>\n"
            "<command-args>请用 beta-skill 整理频谱，再执行 alpha-skill 专用校验。</command-args>"
        )
        records = [
            ("u1", None, "user", command, {}),
            ("m1", "u1", "user", "[File: data.zip; ref=file_1]", {"isMeta": True}),
            ("a1", "m1", "attachment", None, {}),
            ("m2", "a1", "user", "<t3_context>file context</t3_context>", {"isMeta": True}),
            ("m3", "m2", "user", "<ide_opened_file>data.csv</ide_opened_file>", {}),
            ("a2", "m3", "attachment", None, {"sessionId": None, "promptId": None}),
            ("m4", "a2", "user", "[File: settings.txt; ref=file_2]", {"isMeta": True}),
            ("e1", "m4", "user", [{"type": "text", "text": "Base directory for this skill: C:\\skills\\beta-skill\n\n# body"}],
             {"isMeta": True}),
        ]
        rows = []
        for uid, parent, kind, content, metadata in records:
            row = {
                "type": kind, "uuid": uid, "parentUuid": parent, "promptId": "p1",
                "sessionId": "slash-args", "timestamp": "2026-01-02T00:00:00Z", **metadata,
            }
            if content is not None:
                row["message"] = {"content": content}
            rows.append(row)

        self.write_jsonl(self.claude / "sample.jsonl", rows)
        summary = self.run_audit()
        evidence = summary["usage_evidence"]["beta-skill"]
        self.assertEqual([item["kind"] for item in evidence], ["expanded_slash_command"])
        candidates = summary["classifications"]["疑似漏用"]
        self.assertFalse(any(item["skill"] == "beta-skill" for item in candidates))
        self.assertTrue(any(item["skill"] == "alpha-skill" and item["source"]["line"] == 1 for item in candidates))

        for boundary in (
            {"isMeta": False, "message": {"content": "我想先问一个新问题。"}},
            {"isMeta": False, "message": {"content": (
                "<ide_opened_file>first.csv</ide_opened_file>\n"
                "我想先问一个新问题。\n"
                "<ide_opened_file>second.csv</ide_opened_file>"
            )}},
            {"sessionId": "another-session"},
            {"promptId": "another-prompt"},
            {"parentUuid": "m4"},
        ):
            with self.subTest(boundary=boundary):
                interrupted = [*rows[:3], {**rows[3], **boundary}, *rows[4:]]
                self.write_jsonl(self.claude / "sample.jsonl", interrupted)
                summary = self.run_audit()
                self.assertNotIn("beta-skill", summary["usage_evidence"])

    def test_claude_slash_command_ide_hint_and_later_skill_call_share_one_request(self) -> None:
        self.write_jsonl(self.codex / "sample.jsonl", [])
        self.write_jsonl(self.telemetry / "sample.jsonl", [])
        command = (
            "<command-message>beta-skill</command-message>\n<command-name>/beta-skill</command-name>\n"
            "<command-args>整理附件并检查频谱</command-args>"
        )
        rows = [
            {"type": "user", "uuid": "u1", "promptId": "p1", "sessionId": "slash-ide",
             "timestamp": "2026-01-02T00:00:00Z", "message": {"content": command}},
            {"type": "user", "uuid": "ide1", "parentUuid": "u1", "promptId": "p1", "sessionId": "slash-ide",
             "timestamp": "2026-01-02T00:00:01Z",
             "message": {"content": "<ide_opened_file>one.csv</ide_opened_file>"}},
            {"type": "assistant", "uuid": "call1", "parentUuid": "ide1", "sessionId": "slash-ide",
             "timestamp": "2026-01-02T00:00:02Z", "message": {"content": [
                 {"type": "tool_use", "name": "Skill", "id": "skill-call", "input": {"skill": "beta-skill"}}
             ]}},
            {"type": "user", "uuid": "expanded", "parentUuid": "u1", "promptId": "p1", "sessionId": "slash-ide",
             "timestamp": "2026-01-02T00:00:03Z", "message": {"content": [
                 {"type": "text", "text": "Base directory for this skill: C:\\skills\\beta-skill\n\n# body"}
             ]}},
        ]
        self.write_jsonl(self.claude / "sample.jsonl", rows)
        summary = self.run_audit()

        evidence = summary["usage_evidence"]["beta-skill"]
        self.assertEqual(len(evidence), 1)
        self.assertEqual(evidence[0]["evidence_kinds"], ["expanded_slash_command", "skill_tool_use"])
        self.assertEqual(evidence[0]["request_ref"], AUDIT.short_request_ref("slash-ide", "u1"))
        self.assertEqual(summary["classifications"]["疑似漏用"], [])

    def test_claude_queued_prompt_attachment_is_a_request_boundary(self) -> None:
        self.write_jsonl(self.codex / "sample.jsonl", [])
        self.write_jsonl(self.telemetry / "sample.jsonl", [])
        rows = [
            {"type": "user", "uuid": "u1", "promptId": "p1", "sessionId": "queued-boundary",
             "timestamp": "2026-01-02T00:00:00Z", "message": {"content": (
                 "<command-message>beta-skill</command-message>\n<command-name>/beta-skill</command-name>"
             )}},
            {"type": "attachment", "uuid": "queued", "parentUuid": "u1",
             "sessionId": "queued-boundary", "attachment": {
                 "type": "queued_command", "commandMode": "prompt",
                 "prompt": [{"type": "text", "text": "Please use beta-skill for this queued request."}],
             }},
            {"type": "user", "uuid": "expanded", "parentUuid": "queued", "promptId": "p1",
             "sessionId": "queued-boundary", "timestamp": "2026-01-02T00:00:01Z",
             "message": {"content": [{"type": "text", "text": "Base directory for this skill: C:\\skills\\beta-skill\n\n# body"}]}},
            {"type": "assistant", "uuid": "call1", "parentUuid": "queued", "sessionId": "queued-boundary",
             "timestamp": "2026-01-02T00:00:02Z", "message": {"content": [
                 {"type": "tool_use", "name": "Skill", "id": "queued-skill-call", "input": {"skill": "beta-skill"}}
             ]}},
        ]
        self.write_jsonl(self.claude / "sample.jsonl", rows)
        summary = self.run_audit()

        evidence = summary["usage_evidence"].get("beta-skill", [])
        self.assertFalse(any("expanded_slash_command" in item.get("evidence_kinds", []) for item in evidence))
        self.assertEqual(len(evidence), 1)
        self.assertEqual(evidence[0]["evidence_kinds"], ["skill_tool_use"])
        self.assertEqual(evidence[0]["request_ref"], AUDIT.short_request_ref("queued-boundary", "queued"))
        self.assertEqual(summary["warnings"]["unmapped_request_count"], 0)
        self.assertFalse(any(item["source"]["line"] == 2 for item in summary["classifications"]["疑似漏用"]))

    def test_claude_multiple_ide_hints_preserve_slash_command_attribution(self) -> None:
        self.write_jsonl(self.codex / "sample.jsonl", [])
        self.write_jsonl(self.telemetry / "sample.jsonl", [])
        rows = [
            {"type": "user", "uuid": "u1", "promptId": "p1", "sessionId": "multi-ide",
             "timestamp": "2026-01-02T00:00:00Z", "message": {"content": (
                 "<command-message>beta-skill</command-message>\n<command-name>/beta-skill</command-name>"
             )}},
            {"type": "user", "uuid": "ide1", "parentUuid": "u1", "promptId": "p1", "sessionId": "multi-ide",
             "timestamp": "2026-01-02T00:00:01Z", "message": {"content": (
                 "<ide_opened_file>one.csv</ide_opened_file>\n"
                 "<ide_opened_file>two.csv</ide_opened_file>"
             )}},
            {"type": "user", "uuid": "expanded", "parentUuid": "ide1", "promptId": "p1",
             "sessionId": "multi-ide", "timestamp": "2026-01-02T00:00:02Z",
             "message": {"content": [{"type": "text", "text": "Base directory for this skill: C:\\skills\\beta-skill\n\n# body"}]}},
        ]
        self.write_jsonl(self.claude / "sample.jsonl", rows)
        summary = self.run_audit()

        evidence = summary["usage_evidence"]["beta-skill"]
        self.assertEqual(len(evidence), 1)
        self.assertEqual(evidence[0]["evidence_kinds"], ["expanded_slash_command"])
        self.assertEqual(evidence[0]["request_ref"], AUDIT.short_request_ref("multi-ide", "u1"))
        self.assertEqual(summary["classifications"]["疑似漏用"], [])

    def test_claude_expanded_skill_preserves_surrounding_user_text(self) -> None:
        self.write_jsonl(self.codex / "sample.jsonl", [])
        self.write_jsonl(self.telemetry / "sample.jsonl", [])
        rows = [
            {"type": "user", "uuid": "u1", "promptId": "p1", "sessionId": "mixed", "timestamp": "2026-01-02T00:00:00Z",
             "message": {"content": "<command-message>beta-skill</command-message><command-name>/beta-skill</command-name>"}},
            {"type": "user", "uuid": "u2", "parentUuid": "u1", "promptId": "p1", "sessionId": "mixed", "timestamp": "2026-01-02T00:00:01Z",
             "message": {"content": [{"type": "text", "text": "Base directory for this skill: C:\\skills\\beta-skill\n# body"},
                                      {"type": "text", "text": "请执行 alpha-skill 专用校验。"}]}},
        ]
        self.write_jsonl(self.claude / "sample.jsonl", rows)
        summary = self.run_audit()
        self.assertEqual(len(summary["usage_evidence"]["beta-skill"]), 1)
        self.assertTrue(any(item["skill"] == "alpha-skill" and item["source"]["line"] == 2
                            for item in summary["classifications"]["疑似漏用"]))

    def test_claude_only_user_prompts_raise_missed_use_candidates(self) -> None:
        self.write_jsonl(self.codex / "sample.jsonl", [])
        self.write_jsonl(self.telemetry / "sample.jsonl", [])
        common = {"timestamp": "2026-01-02T01:00:00Z", "sessionId": "session"}
        generated = (
            {"isCompactSummary": True},
            {"origin": {"kind": "task-notification"}},
            {"isSidechain": True, "agentId": "worker"},
        )
        genuine = (
            "Could alpha-skill read a summary?",
            "What does <task-notification> mean in alpha-skill?",
            "This session is being continued. How does alpha-skill work?",
        )
        for metadata in generated:
            with self.subTest(metadata=metadata):
                prompt = dict(common, type="user", uuid="injected", message={"content": "Use alpha-skill"}, **metadata)
                call = dict(common, type="assistant", uuid="reply", parentUuid="injected", message={
                    "content": [{"type": "tool_use", "name": "Skill", "id": "call", "input": {"skill": "beta-skill"}}]
                })
                self.write_jsonl(self.claude / "sample.jsonl", [prompt, call])
                summary = self.run_audit()
                self.assertEqual(summary["classifications"]["疑似漏用"], [])
                self.assertEqual(len(summary["usage_evidence"]["beta-skill"]), 1)
        for text in genuine:
            with self.subTest(text=text):
                self.write_jsonl(self.claude / "sample.jsonl", [dict(common, type="user", uuid="human", message={"content": text})])
                candidates = self.run_audit()["classifications"]["疑似漏用"]
                self.assertEqual([item["skill"] for item in candidates], ["alpha-skill"])

    def test_claude_deduplicates_repeated_skill_tools_by_ancestor_user(self) -> None:
        self.write_jsonl(self.codex / "sample.jsonl", [])
        self.write_jsonl(
            self.claude / "sample.jsonl",
            [
                {
                    "type": "user",
                    "uuid": "u1",
                    "parentUuid": None,
                    "sessionId": "claude-request-dedupe",
                    "timestamp": "2026-01-02T00:00:00Z",
                    "message": {"content": "请检查频谱。"},
                },
                {
                    "type": "assistant",
                    "uuid": "a1",
                    "parentUuid": "u1",
                    "sessionId": "claude-request-dedupe",
                    "timestamp": "2026-01-02T00:00:10Z",
                    "message": {"content": [{"type": "tool_use", "id": "tool-1", "name": "Skill", "input": {"skill": "beta-skill"}}]},
                },
                {
                    "type": "assistant",
                    "uuid": "a2",
                    "parentUuid": "a1",
                    "sessionId": "claude-request-dedupe",
                    "timestamp": "2026-01-02T00:00:20Z",
                    "message": {"content": [{"type": "tool_use", "id": "tool-2", "name": "Skill", "input": {"skill": "beta-skill"}}]},
                },
                {
                    "type": "user",
                    "uuid": "u2",
                    "parentUuid": "a2",
                    "sessionId": "claude-request-dedupe",
                    "timestamp": "2026-01-02T00:01:00Z",
                    "message": {"content": "再次检查频谱。"},
                },
                {
                    "type": "assistant",
                    "uuid": "a3",
                    "parentUuid": "u2",
                    "sessionId": "claude-request-dedupe",
                    "timestamp": "2026-01-02T00:01:10Z",
                    "message": {"content": [{"type": "tool_use", "id": "tool-3", "name": "Skill", "input": {"skill": "beta-skill"}}]},
                },
            ],
        )
        self.write_jsonl(self.telemetry / "sample.jsonl", [])
        summary = self.run_audit()
        beta = next(item for item in summary["classifications"]["已用"] if item["skill"] == "beta-skill")
        self.assertEqual(beta["claude_skill_calls"], 2)
        self.assertEqual(beta["claude_requests"], 2)
        self.assertEqual(len(summary["usage_evidence"]["beta-skill"]), 2)

    def test_claude_tool_result_user_record_does_not_split_the_request(self) -> None:
        self.write_jsonl(self.codex / "sample.jsonl", [])
        self.write_jsonl(
            self.claude / "sample.jsonl",
            [
                {
                    "type": "user",
                    "uuid": "u1",
                    "parentUuid": None,
                    "sessionId": "claude-tool-result",
                    "timestamp": "2026-01-02T00:00:00Z",
                    "message": {"content": "请检查频谱。"},
                },
                {
                    "type": "assistant",
                    "uuid": "a1",
                    "parentUuid": "u1",
                    "sessionId": "claude-tool-result",
                    "timestamp": "2026-01-02T00:00:10Z",
                    "message": {"content": [{"type": "tool_use", "id": "shell-1", "name": "Bash", "input": {"command": "echo test"}}]},
                },
                {
                    "type": "user",
                    "uuid": "tool-result-1",
                    "parentUuid": "a1",
                    "sessionId": "claude-tool-result",
                    "timestamp": "2026-01-02T00:00:11Z",
                    "message": {"content": [{"type": "tool_result", "tool_use_id": "shell-1", "content": "ok"}]},
                },
                {
                    "type": "assistant",
                    "uuid": "a2",
                    "parentUuid": "tool-result-1",
                    "sessionId": "claude-tool-result",
                    "timestamp": "2026-01-02T00:00:20Z",
                    "message": {"content": [{"type": "tool_use", "id": "skill-1", "name": "Skill", "input": {"skill": "beta-skill"}}]},
                },
            ],
        )
        self.write_jsonl(self.telemetry / "sample.jsonl", [])
        summary = self.run_audit()
        beta = next(item for item in summary["classifications"]["已用"] if item["skill"] == "beta-skill")
        self.assertEqual(beta["claude_requests"], 1)
        self.assertEqual(summary["warnings"]["unmapped_request_count"], 0)

    def test_weekly_window_is_left_closed_and_right_open(self) -> None:
        self.write_jsonl(
            self.codex / "sample.jsonl",
            [
                {
                    "type": "session_meta",
                    "timestamp": "2026-01-01T00:00:00Z",
                    "payload": {"id": "codex-window"},
                },
                *[
                    {
                        "type": "event_msg",
                        "timestamp": timestamp,
                        "payload": {
                            "type": "item_completed",
                            "turn_id": turn_id,
                            "item": {"type": "UserMessage", "id": turn_id, "content": "$alpha-skill"},
                        },
                    }
                    for turn_id, timestamp in (
                        ("at-start", "2026-01-01T00:00:00Z"),
                        ("before-end", "2026-01-01T23:59:59Z"),
                        ("at-end", "2026-01-02T00:00:00Z"),
                    )
                ],
            ],
        )
        self.write_jsonl(self.claude / "sample.jsonl", [])
        self.write_jsonl(self.telemetry / "sample.jsonl", [])
        summary = self.run_audit(
            "--window-start",
            "2026-01-01T00:00:00Z",
            "--window-end",
            "2026-01-02T00:00:00Z",
            "--timezone",
            "Asia/Shanghai",
        )
        alpha = next(item for item in summary["classifications"]["已用"] if item["skill"] == "alpha-skill")
        self.assertEqual(alpha["codex_requests"], 2)
        self.assertEqual(summary["version"], "skill-usage-audit-v7")
        self.assertEqual(summary["configuration"]["count_unit"], "request")
        self.assertEqual(summary["window"]["kind"], "weekly")

    def test_unmapped_usage_evidence_is_warned_and_not_counted(self) -> None:
        self.write_jsonl(
            self.codex / "sample.jsonl",
            [
                {
                    "type": "session_meta",
                    "timestamp": "2026-01-01T00:00:00Z",
                    "payload": {"id": "codex-unmapped"},
                },
                {
                    "type": "event_msg",
                    "timestamp": "2026-01-01T00:00:10Z",
                    "payload": {
                        "type": "item_completed",
                        "item": {
                            "type": "CommandExecution",
                            "id": "orphan-command",
                            "command": "Get-Content skills-a/alpha-skill/SKILL.md",
                            "status": "completed",
                            "exit_code": 0,
                        },
                    },
                },
            ],
        )
        self.write_jsonl(
            self.claude / "sample.jsonl",
            [
                {
                    "type": "assistant",
                    "uuid": "orphan-assistant",
                    "parentUuid": "missing-user",
                    "sessionId": "claude-unmapped",
                    "timestamp": "2026-01-02T00:00:10Z",
                    "message": {"content": [{"type": "tool_use", "id": "orphan-tool", "name": "Skill", "input": {"skill": "beta-skill"}}]},
                }
            ],
        )
        self.write_jsonl(self.telemetry / "sample.jsonl", [])
        summary = self.run_audit()
        self.assertEqual(summary["warnings"]["unmapped_request_count"], 2)
        self.assertEqual(summary["classifications"]["已用"], [])

    def test_unmapped_evidence_outside_window_does_not_block_week(self) -> None:
        self.write_jsonl(self.codex / "sample.jsonl", [])
        self.write_jsonl(
            self.claude / "sample.jsonl",
            [
                {
                    "type": "assistant",
                    "uuid": "old-orphan",
                    "parentUuid": "missing-user",
                    "sessionId": "claude-old-unmapped",
                    "timestamp": "2025-12-01T00:00:00Z",
                    "message": {"content": [{"type": "tool_use", "id": "old-tool", "name": "Skill", "input": {"skill": "beta-skill"}}]},
                }
            ],
        )
        self.write_jsonl(self.telemetry / "sample.jsonl", [])
        summary = self.run_audit(
            "--window-start",
            "2026-01-01T00:00:00Z",
            "--window-end",
            "2026-01-08T00:00:00Z",
        )
        self.assertEqual(summary["warnings"]["unmapped_request_count"], 0)

    def test_suspected_missed_use_uses_description_rules(self) -> None:
        summary = self.run_audit()
        pairs = {(item["skill"], item["host"]) for item in summary["classifications"]["疑似漏用"]}
        self.assertIn(("beta-skill", "codex"), pairs)
        self.assertIn(("alpha-skill", "claude"), pairs)
        self.assertNotIn(("beta-skill", "claude"), pairs)
        for item in summary["classifications"]["疑似漏用"]:
            self.assertTrue(any(term.lower() in item["excerpt"].lower() for term in item["matched_terms"]))

    def test_parse_and_missing_field_warnings_are_separate(self) -> None:
        summary = self.run_audit()
        warnings = summary["warnings"]
        self.assertEqual(warnings["parse_error_count"], 2)
        self.assertEqual(warnings["missing_field_count"], 3)
        self.assertEqual(warnings["non_text_user_record_count"], 0)
        self.assertTrue(all("detail" in item for item in warnings["parse_errors"]))

    def test_image_only_codex_message_is_not_a_missing_field(self) -> None:
        with (self.codex / "sample.jsonl").open("a", encoding="utf-8") as handle:
            handle.write(
                '{"type":"event_msg","timestamp":"2026-01-01T00:05:00Z",'
                '"payload":{"type":"user_message","message":"\\n",'
                '"images":["data:image/png;base64,fixture"]}}\n'
            )
        summary = self.run_audit()
        warnings = summary["warnings"]
        self.assertEqual(warnings["missing_field_count"], 3)
        self.assertEqual(warnings["non_text_user_record_count"], 1)
        self.assertIn("only image or attachment", warnings["non_text_user_records"][0]["detail"])

    def test_bridge_workspace_session_is_excluded(self) -> None:
        summary = self.run_audit()
        self.assertEqual(summary["warnings"]["bridge_copy_excluded_count"], 1)
        alpha_events = summary["usage_evidence"]["alpha-skill"]
        self.assertFalse(any(event["host"] == "claude" for event in alpha_events))

    def test_excerpts_are_redacted_and_limited(self) -> None:
        with (self.codex / "sample.jsonl").open("a", encoding="utf-8") as handle:
            handle.write(
                '{"type":"event_msg","timestamp":"2026-01-01T00:05:00Z",'
                '"payload":{"type":"user_message","message":"$alpha-skill 读取 /home/example/private.txt"}}\n'
            )
        summary = self.run_audit("--excerpt-chars", "80")
        serialized = json.dumps(summary, ensure_ascii=False)
        self.assertNotIn("demo@example.com", serialized)
        self.assertNotIn("C:\\Private", serialized)
        self.assertNotIn("/home/example", serialized)
        for events in summary["usage_evidence"].values():
            for event in events:
                self.assertLessEqual(len(event.get("excerpt", "")), 80)

    def test_no_excerpt_removes_all_excerpt_fields(self) -> None:
        summary = self.run_audit("--no-excerpt")
        self.assertNotIn('"excerpt"', json.dumps(summary, ensure_ascii=False))

    def test_hygiene_intersection_only_marks_unused_skill(self) -> None:
        hygiene = self.root / "hygiene.json"
        hygiene.write_text(
            json.dumps(
                {
                    "findings": {
                        "duplicate_candidates": [],
                        "overlap_candidates": [
                            {"left": "alpha-skill", "right": "gamma-skill"}
                        ],
                    }
                }
            ),
            encoding="utf-8",
        )
        self.make_skill(self.skills_b, "gamma-skill", "gamma-skill", "只用于伽马检查。")
        summary = self.run_audit("--hygiene-summary", str(hygiene))
        redundant = [item["skill"] for item in summary["classifications"]["可能冗余"]]
        self.assertEqual(redundant, ["gamma-skill"])

    def test_report_paths_do_not_persist_absolute_input_roots(self) -> None:
        summary = self.run_audit()
        summary_path = self.reports / "usage" / "manifests" / "2026-01-03" / "summary.json"
        weekly_path = self.reports / "usage" / "weekly" / "2026-01-03.md"
        self.assertTrue(summary_path.is_file())
        self.assertTrue(weekly_path.is_file())
        serialized = summary_path.read_text(encoding="utf-8")
        self.assertNotIn(str(self.root), serialized)
        self.assertTrue(summary["warnings"]["codex_implicit_usage_not_captured"])

    def test_path_only_skill_name_does_not_create_candidate(self) -> None:
        with (self.codex / "sample.jsonl").open("a", encoding="utf-8") as handle:
            handle.write(
                '{"type":"event_msg","timestamp":"2026-01-01T00:06:00Z",'
                '"payload":{"type":"user_message","message":"比较 C:\\\\skills\\\\beta-skill\\\\config.txt 的哈希。"}}\n'
            )
        summary = self.run_audit()
        self.assertFalse(
            any(
                item["timestamp"] == "2026-01-01T00:06:00Z"
                for item in summary["classifications"]["疑似漏用"]
            )
        )

    def test_cli_accepts_repeated_roots(self) -> None:
        result = subprocess.run(
            [
                sys.executable,
                str(SCRIPT),
                "--reports-root",
                str(self.reports),
                "--date",
                "2026-01-04",
                "--skills-root",
                str(self.skills_a),
                "--skills-root",
                str(self.skills_b),
                "--codex-sessions-root",
                str(self.codex),
                "--claude-projects-root",
                str(self.claude),
                "--claude-telemetry-root",
                str(self.telemetry),
                "--no-excerpt",
            ],
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("summary:", result.stdout)

    def test_missing_default_telemetry_spool_is_optional(self) -> None:
        argv = [
            "--reports-root",
            str(self.reports),
            "--date",
            "2026-01-03",
            "--skills-root",
            str(self.skills_a),
            "--skills-root",
            str(self.skills_b),
            "--codex-sessions-root",
            str(self.codex),
            "--claude-projects-root",
            str(self.claude),
        ]
        with patch.object(Path, "home", return_value=self.root):
            summary = AUDIT.audit(AUDIT.parse_args(argv))
        self.assertEqual(summary["warnings"]["missing_roots"], [])
        self.assertIn("claude-telemetry", summary["warnings"]["missing_optional_roots"])
        self.assertIn("agy-brain", summary["warnings"]["missing_optional_roots"])
        self.assertIn("agy-t3", summary["warnings"]["missing_optional_roots"])
        self.assertEqual(
            summary["configuration"]["claude_telemetry_roots"],
            ["claude-telemetry"],
        )

    def test_explicit_missing_telemetry_root_remains_required(self) -> None:
        required, optional = AUDIT.split_missing_roots(
            [
                AUDIT.RootSpec(
                    "claude-telemetry-1",
                    self.root / "missing-custom-telemetry",
                    "claude_telemetry",
                )
            ]
        )
        self.assertEqual(required, ["claude-telemetry-1"])
        self.assertEqual(optional, [])

    def test_candidate_limit_prioritizes_different_skills(self) -> None:
        collector = AUDIT.CandidateCollector(10)
        for skill_index in range(20):
            for event_index in range(6):
                collector.add(
                    {
                        "skill": f"skill-{skill_index:02d}",
                        "host": "codex",
                        "timestamp": f"2026-01-01T00:{event_index:02d}:00Z",
                        "source": {"root_id": "fixture", "path": "sample.jsonl", "line": event_index + 1},
                        "score": 100,
                    }
                )
        items = collector.items()
        self.assertEqual(len(items), 10)
        self.assertEqual(len({item["skill"] for item in items}), 10)
        self.assertEqual(collector.total, 120)
        self.assertEqual(collector.unique_skills, 20)

    def test_agy_prefers_transcript_full_and_fallback_decodes_double_encoded_args(self) -> None:
        agy_root = self.root / "agy-history"
        conv_full = agy_root / "conv-full" / ".system_generated" / "logs"
        conv_compact = agy_root / "conv-compact" / ".system_generated" / "logs"
        conv_full.mkdir(parents=True)
        conv_compact.mkdir(parents=True)

        alpha_path = str(self.skills_a / "alpha-skill" / "SKILL.md")
        beta_path = str(self.skills_b / "beta-skill" / "SKILL.md")

        # conv-full has both transcript_full.jsonl and compact transcript.jsonl;
        # full must win and compact must not double-count or trigger truncation.
        self.write_jsonl(
            conv_full / "transcript_full.jsonl",
            [
                {
                    "step_index": 0,
                    "source": "USER_EXPLICIT",
                    "type": "USER_INPUT",
                    "status": "DONE",
                    "created_at": "2026-01-02T01:00:00Z",
                    "content": (
                        "<USER_REQUEST>\n<t3_code_instructions>\nIgnore beta-skill $beta-skill here.\n"
                        "</t3_code_instructions>\n<user_request>\n请使用 $alpha-skill 执行校验。\n</user_request>\n"
                        "</USER_REQUEST>\n<ADDITIONAL_METADATA>time</ADDITIONAL_METADATA>"
                    ),
                },
                {
                    "step_index": 1,
                    "source": "MODEL",
                    "type": "PLANNER_RESPONSE",
                    "status": "DONE",
                    "created_at": "2026-01-02T01:00:01Z",
                    "tool_calls": [
                        {"name": "read_file", "args": {"Path": alpha_path}},
                    ],
                },
                {
                    "step_index": 2,
                    "source": "MODEL",
                    "type": "GENERIC",
                    "status": "DONE",
                    "created_at": "2026-01-02T01:00:02Z",
                    "content": "Created At: 2026-01-02\nCompleted At: 2026-01-02\nShowing lines 1-5 of 5\n1: ---",
                },
            ],
        )
        self.write_jsonl(
            conv_full / "transcript.jsonl",
            [
                {
                    "step_index": 0,
                    "source": "USER_EXPLICIT",
                    "type": "USER_INPUT",
                    "status": "DONE",
                    "created_at": "2026-01-02T01:00:00Z",
                    "content": "<USER_REQUEST>truncated",
                    "truncated_fields": ["content"],
                },
            ],
        )

        # conv-compact only has transcript.jsonl with double-JSON-encoded Path arg.
        self.write_jsonl(
            conv_compact / "transcript.jsonl",
            [
                {
                    "step_index": 0,
                    "source": "USER_EXPLICIT",
                    "type": "USER_INPUT",
                    "status": "DONE",
                    "created_at": "2026-01-02T02:00:00Z",
                    "content": "<USER_REQUEST>\n帮我整理频谱和曲线。\n</USER_REQUEST>",
                },
                {
                    "step_index": 1,
                    "source": "MODEL",
                    "type": "PLANNER_RESPONSE",
                    "status": "DONE",
                    "created_at": "2026-01-02T02:00:01Z",
                    "tool_calls": [
                        {"name": "read_file", "args": {"Path": json.dumps(beta_path)}},
                    ],
                },
                {
                    "step_index": 2,
                    "source": "MODEL",
                    "type": "GENERIC",
                    "status": "DONE",
                    "created_at": "2026-01-02T02:00:02Z",
                    "content": "Showing lines 1-5 of 5\n1: ---",
                },
            ],
        )

        self.write_jsonl(self.codex / "sample.jsonl", [])
        self.write_jsonl(self.claude / "sample.jsonl", [])
        self.write_jsonl(self.telemetry / "sample.jsonl", [])
        summary = self.run_audit("--agy-sessions-root", str(agy_root))
        self.assertEqual(summary["counts"]["agy_history_files"], 2)
        self.assertEqual(summary["warnings"]["truncated_user_record_count"], 0)
        used = {item["skill"]: item for item in summary["classifications"]["已用"]}
        self.assertEqual(used["alpha-skill"]["agy_requests"], 1)
        self.assertEqual(used["alpha-skill"]["agy_explicit"], 1)
        self.assertEqual(used["alpha-skill"]["agy_observed_reads"], 1)
        self.assertEqual(used["beta-skill"]["agy_requests"], 1)
        self.assertEqual(used["beta-skill"]["agy_observed_reads"], 1)
        # <t3_code_instructions> mentioning beta-skill must not produce a missed-use candidate
        self.assertEqual(summary["classifications"]["疑似漏用"], [])

    def test_agy_strips_nested_t3_instructions_inside_user_request_and_ignores_delegated_wakeup(self) -> None:
        agy_root = self.root / "agy-nested"
        logs_dir = agy_root / "conv-nested" / ".system_generated" / "logs"
        logs_dir.mkdir(parents=True)
        alpha_path = str(self.skills_a / "alpha-skill" / "SKILL.md")

        nested_input = (
            "<USER_REQUEST>\n"
            "<user_request>\n"
            "<t3_code_instructions>\nIgnore $beta-skill and 频谱整理和曲线检查 here.\n</t3_code_instructions>\n"
            "请帮我做一次常规问候。\n"
            "<runtime_info>Ignore $alpha-skill in runtime_info.</runtime_info>\n"
            "</user_request>\n"
            "</USER_REQUEST>"
        )
        extracted = AUDIT.extract_antigravity_user_text(nested_input)
        self.assertEqual(extracted, "请帮我做一次常规问候。")
        self.assertNotIn("beta-skill", extracted)
        self.assertNotIn("alpha-skill", extracted)

        self.write_jsonl(
            logs_dir / "transcript_full.jsonl",
            [
                {
                    "step_index": 0,
                    "source": "USER_EXPLICIT",
                    "type": "USER_INPUT",
                    "status": "DONE",
                    "created_at": "2026-01-02T01:30:00Z",
                    "content": nested_input,
                },
                {
                    "step_index": 1,
                    "source": "USER_EXPLICIT",
                    "type": "USER_INPUT",
                    "status": "DONE",
                    "created_at": "2026-01-02T01:35:00Z",
                    "content": (
                        "<user_request>\n"
                        "Delegated task node:delegated-task:1 in child thread thread:1 [completed]:\n"
                        "Report mentions $beta-skill and 频谱整理和曲线检查 in review text.\n"
                        "</user_request>"
                    ),
                },
                {
                    "step_index": 2,
                    "source": "MODEL",
                    "type": "PLANNER_RESPONSE",
                    "status": "DONE",
                    "created_at": "2026-01-02T01:35:01Z",
                    "tool_calls": [{"name": "read_file", "args": {"Path": alpha_path}}],
                },
                {
                    "step_index": 3,
                    "source": "MODEL",
                    "type": "GENERIC",
                    "status": "DONE",
                    "created_at": "2026-01-02T01:35:02Z",
                    "content": "Showing lines 1-5 of 5\n1: ---",
                },
            ],
        )
        self.write_jsonl(self.codex / "sample.jsonl", [])
        self.write_jsonl(self.claude / "sample.jsonl", [])
        self.write_jsonl(self.telemetry / "sample.jsonl", [])
        summary = self.run_audit("--agy-sessions-root", str(agy_root))
        used = {item["skill"]: item for item in summary["classifications"]["已用"]}
        self.assertNotIn("beta-skill", used)
        self.assertEqual(used["alpha-skill"]["agy_requests"], 1)
        self.assertEqual(used["alpha-skill"]["agy_explicit"], 0)
        self.assertEqual(used["alpha-skill"]["agy_observed_reads"], 1)
        self.assertEqual(summary["classifications"]["疑似漏用"], [])

    def test_agy_filters_non_done_and_error_tools_and_flags_truncated_compact_user(self) -> None:
        agy_root = self.root / "agy-errors"
        logs_dir = agy_root / "conv-err" / ".system_generated" / "logs"
        logs_dir.mkdir(parents=True)
        alpha_path = str(self.skills_a / "alpha-skill" / "SKILL.md")
        beta_path = str(self.skills_b / "beta-skill" / "SKILL.md")

        self.write_jsonl(
            logs_dir / "transcript.jsonl",
            [
                {
                    "step_index": 0,
                    "source": "USER_EXPLICIT",
                    "type": "USER_INPUT",
                    "status": "DONE",
                    "created_at": "2026-01-02T03:00:00Z",
                    "content": "<USER_REQUEST>truncated...",
                    "truncated_fields": ["content"],
                },
                {
                    "step_index": 1,
                    "source": "MODEL",
                    "type": "PLANNER_RESPONSE",
                    "status": "RUNNING",
                    "created_at": "2026-01-02T03:00:01Z",
                    "tool_calls": [{"name": "read_file", "args": {"Path": alpha_path}}],
                },
                {
                    "step_index": 2,
                    "source": "MODEL",
                    "type": "GENERIC",
                    "status": "DONE",
                    "created_at": "2026-01-02T03:00:02Z",
                    "content": "ok",
                },
                {
                    "step_index": 3,
                    "source": "MODEL",
                    "type": "PLANNER_RESPONSE",
                    "status": "DONE",
                    "created_at": "2026-01-02T03:00:03Z",
                    "tool_calls": [
                        {"name": "read_file", "args": {"Path": alpha_path}},
                        {"name": "read_file", "args": {"Path": alpha_path}},
                        {"name": "read_file", "args": {"Path": alpha_path}},
                        {"name": "run_command", "args": {"CommandLine": f"Get-Content {beta_path}"}},
                    ],
                },
                {
                    "step_index": 4,
                    "source": "MODEL",
                    "type": "GENERIC",
                    "status": "ERROR",
                    "created_at": "2026-01-02T03:00:04Z",
                    "content": "failed",
                },
                {
                    "step_index": 5,
                    "source": "MODEL",
                    "type": "GENERIC",
                    "status": "INVALID",
                    "created_at": "2026-01-02T03:00:05Z",
                    "content": "invalid",
                },
                {
                    "step_index": 6,
                    "source": "MODEL",
                    "type": "GENERIC",
                    "status": "DONE",
                    "created_at": "2026-01-02T03:00:06Z",
                    "content": "Created At: x\nCompleted At: y\nEncountered error in tool execution: file not found",
                },
                {
                    "step_index": 7,
                    "source": "MODEL",
                    "type": "GENERIC",
                    "status": "DONE",
                    "created_at": "2026-01-02T03:00:07Z",
                    "content": "Command exited with code 1.\nNot found",
                },
            ],
        )
        self.write_jsonl(self.codex / "sample.jsonl", [])
        self.write_jsonl(self.claude / "sample.jsonl", [])
        self.write_jsonl(self.telemetry / "sample.jsonl", [])
        summary = self.run_audit("--agy-sessions-root", str(agy_root))
        self.assertEqual(summary["classifications"]["已用"], [])
        self.assertEqual(summary["warnings"]["truncated_user_record_count"], 1)

    def test_agy_subagent_excluded_from_candidates_but_keeps_skill_read(self) -> None:
        agy_root = self.root / "agy-subagent"
        logs_dir = agy_root / "sub-1" / ".system_generated" / "logs"
        logs_dir.mkdir(parents=True)
        alpha_path = str(self.skills_a / "alpha-skill" / "SKILL.md")
        self.write_jsonl(
            logs_dir / "transcript_full.jsonl",
            [
                {
                    "step_index": 0,
                    "source": "SYSTEM",
                    "type": "SYSTEM_MESSAGE",
                    "status": "DONE",
                    "created_at": "2026-01-02T04:00:00Z",
                    "content": "请检查频谱整理和曲线检查，发现绘图与数据问题。",
                },
                {
                    "step_index": 1,
                    "source": "MODEL",
                    "type": "PLANNER_RESPONSE",
                    "status": "DONE",
                    "created_at": "2026-01-02T04:00:01Z",
                    "tool_calls": [{"name": "read_file", "args": {"Path": alpha_path}}],
                },
                {
                    "step_index": 2,
                    "source": "MODEL",
                    "type": "GENERIC",
                    "status": "DONE",
                    "created_at": "2026-01-02T04:00:02Z",
                    "content": "Showing lines 1-5 of 5\n1: ---",
                },
            ],
        )
        self.write_jsonl(self.codex / "sample.jsonl", [])
        self.write_jsonl(self.claude / "sample.jsonl", [])
        self.write_jsonl(self.telemetry / "sample.jsonl", [])
        summary = self.run_audit("--agy-sessions-root", str(agy_root))
        self.assertEqual(summary["warnings"]["subagent_candidate_excluded_count"], 1)
        self.assertEqual(summary["classifications"]["疑似漏用"], [])
        used = {item["skill"]: item for item in summary["classifications"]["已用"]}
        self.assertEqual(used["alpha-skill"]["agy_requests"], 1)
        self.assertEqual(used["alpha-skill"]["agy_observed_reads"], 1)

    def test_agy_runtime_active_without_history_roots_blocks_completeness(self) -> None:
        fake_home = self.root / "fake-home"
        for rel in (
            ".codex/skills/alpha-skill",
            ".claude/skills/alpha-skill",
            ".gemini/config/skills/alpha-skill",
            ".agents/skills/alpha-skill",
            ".codex/plugins/cache",
            ".codex/sessions",
            ".codex/archived_sessions",
            ".claude/projects",
        ):
            (fake_home / rel).mkdir(parents=True, exist_ok=True)
        for rel in (".codex/skills", ".claude/skills", ".gemini/config/skills", ".agents/skills"):
            (fake_home / rel / "alpha-skill" / "SKILL.md").write_text(
                "---\nname: alpha-skill\ndescription: test\n---\n", encoding="utf-8"
            )
        argv = [
            "--reports-root",
            str(self.reports),
            "--date",
            "2026-01-03",
        ]
        with patch.object(Path, "home", return_value=fake_home):
            summary = AUDIT.audit(AUDIT.parse_args(argv))
        self.assertIn("agy-brain", summary["warnings"]["missing_roots"])
        self.assertIn("agy-t3", summary["warnings"]["missing_roots"])

    def test_estimate_agy_context_budget_shortest_first_and_path_free(self) -> None:
        cfg_root = self.root / "budget-skills"
        self.make_skill(cfg_root, "short-a", "short-a", "短描述。")
        self.make_skill(cfg_root, "medium-b", "medium-b", "中等长度描述" * 8)
        self.make_skill(cfg_root, "long-c", "long-c", "非常长的描述" * 30)
        display_root = self.root / ("x" * 64) / "config" / "skills"
        estimate = AUDIT.estimate_agy_context_budget(
            cfg_root,
            display_skills_root=display_root,
            budget_bytes=420,
        )
        assert estimate is not None
        self.assertTrue(estimate["is_estimate"])
        self.assertEqual(estimate["basis"], AUDIT.AGY_BUDGET_BASIS)
        self.assertEqual(estimate["total_skills"], 3)
        self.assertIn("long-c", estimate["estimated_excluded_skills"])
        self.assertNotIn("short-a", estimate["estimated_excluded_skills"])
        self.assertNotIn(str(self.root), json.dumps(estimate, ensure_ascii=False))

        # Also verify CLI flag works and never leaks paths
        self.write_jsonl(self.codex / "sample.jsonl", [])
        self.write_jsonl(self.claude / "sample.jsonl", [])
        self.write_jsonl(self.telemetry / "sample.jsonl", [])
        summary = self.run_audit(
            "--agy-budget-root",
            str(cfg_root),
            "--agy-budget-display-root",
            str(display_root),
            "--agy-budget-bytes",
            "420",
        )
        self.assertEqual(summary["agy_context_budget"]["estimated_excluded_skills"], estimate["estimated_excluded_skills"])
        self.assertNotIn(str(self.root), json.dumps(summary["agy_context_budget"], ensure_ascii=False))

    def test_estimate_agy_context_budget_honors_skills_json_exclude_and_mounted_builtins(self) -> None:
        cfg_root = self.root / "gemini-home" / "config" / "skills"
        self.make_skill(cfg_root, "short-a", "short-a", "短描述。")
        # agy ignores Claude's disable-model-invocation; it must still count unless in skills.json exclude.
        dmi_dir = cfg_root / "dmi-b"
        dmi_dir.mkdir(parents=True, exist_ok=True)
        (dmi_dir / "SKILL.md").write_text(
            "---\nname: dmi-b\ndescription: 点名技能仍在agy列表\ndisable-model-invocation: true\n---\n正文\n",
            encoding="utf-8",
        )
        self.make_skill(cfg_root, "long-c", "long-c", "非常长的描述" * 30)

        profile_dir = self.root / "t3-prof"
        display_root = profile_dir / "config" / "skills"
        display_root.mkdir(parents=True, exist_ok=True)
        (profile_dir / "config" / "skills.json").write_text(
            json.dumps({"exclude": ["long-c"]}), encoding="utf-8"
        )
        (profile_dir / "config" / "config.json").write_text(
            json.dumps({"plugins": {"swarm": {"enabled": True}}}), encoding="utf-8"
        )

        builtin_root = profile_dir / "antigravity-acp" / "builtin" / "skills"
        self.make_skill(builtin_root, "agy-customizations", "agy-customizations", "内置定制说明")
        self.make_skill(builtin_root, "swarm_monitor", "swarm_monitor", "内置swarm监控")
        # Unmounted embedded builtin directory must be ignored:
        self.make_skill(builtin_root, "migrate-workflows", "migrate-workflows", "未挂载内置技能" * 20)

        estimate = AUDIT.estimate_agy_context_budget(
            cfg_root,
            display_skills_root=display_root,
            builtin_skills_root=builtin_root,
            budget_bytes=800,
        )
        assert estimate is not None
        self.assertEqual(estimate["config_excluded_count"], 1)
        self.assertEqual(estimate["user_skills"], 2)  # short-a + dmi-b (long-c excluded via skills.json)
        self.assertEqual(estimate["builtin_skills"], 2)  # agy-customizations + swarm_monitor only
        self.assertEqual(estimate["estimated_excluded_count"], 0)
        self.assertEqual(estimate["estimated_excluded_skills"], [])


    def test_t3_wrappers_and_non_user_headers_are_excluded_from_missed_use(self) -> None:
        self.make_skill(self.skills_a, "t3-alpha", "t3-alpha", "处理飞书多维表格与架构评审。")
        self.make_skill(self.skills_a, "t3-beta", "t3-beta", "处理网页访问与浏览器操作。")
        self.write_jsonl(
            self.claude / "delegated.jsonl",
            [
                {
                    "type": "user",
                    "uuid": "u-delegated",
                    "sessionId": "s-claude",
                    "timestamp": "2026-01-02T03:00:00Z",
                    "message": {
                        "role": "user",
                        "content": '[T3 Code: the agent in T3 thread "t-1" sent this message, not the user.]\n\n请审查飞书多维表格方案。',
                    },
                },
                {
                    "type": "user",
                    "uuid": "u-human",
                    "sessionId": "s-claude",
                    "timestamp": "2026-01-02T03:05:00Z",
                    "message": {
                        "role": "user",
                        "content": "请帮我处理飞书多维表格架构评审。",
                    },
                },
            ],
        )
        agy_root = self.root / "agy-t3"
        logs_dir = agy_root / "conv-1" / ".system_generated" / "logs"
        logs_dir.mkdir(parents=True, exist_ok=True)
        self.write_jsonl(
            logs_dir / "transcript_full.jsonl",
            [
                {
                    "step_index": 0,
                    "source": "USER_EXPLICIT",
                    "type": "USER_INPUT",
                    "status": "DONE",
                    "created_at": "2026-01-02T04:00:00Z",
                    "content": (
                        "<user_request>Context handoff (full_thread_summary):\n"
                        "Earlier turn discussed 处理飞书多维表格与架构评审 and 处理网页访问与浏览器操作.\n\n"
                        "User message:\n好的，收到。\n"
                        "<assistant_citations>处理网页访问与浏览器操作</assistant_citations>"
                        "<t3_context version=\"1\">处理飞书多维表格与架构评审</t3_context>"
                        "</user_request>"
                    ),
                }
            ],
        )
        self.write_jsonl(self.codex / "sample.jsonl", [])
        self.write_jsonl(self.telemetry / "sample.jsonl", [])
        summary = self.run_audit("--agy-sessions-root", str(agy_root))
        missed = [m for m in summary["classifications"]["疑似漏用"] if m["skill"] in {"t3-alpha", "t3-beta"}]
        self.assertEqual(len(missed), 1)
        self.assertEqual(missed[0]["host"], "claude")
        self.assertEqual(missed[0]["skill"], "t3-alpha")

    def test_inactive_host_skill_not_reported_as_missed_use_on_other_host(self) -> None:
        inventory = {
            "zotero-sync": AUDIT.SkillInfo(
                key="zotero-sync",
                name="zotero-sync",
                descriptions={"处理飞书多维表格与架构评审。"},
                locations=[{"root_id": "claude-runtime", "path": "zotero-sync/SKILL.md", "active_hosts": ["claude"]}],
            )
        }
        AUDIT.build_trigger_terms(inventory)
        matcher = AUDIT.TriggerMatcher(inventory)
        candidates = AUDIT.CandidateCollector(50)
        args = AUDIT.parse_args(["--reports-root", str(self.reports), "--date", "2026-01-03"])
        msg_agy = AUDIT.MessageRecord(
            host="agy", session_id="s1", timestamp="2026-01-02T05:00:00Z",
            text="请帮我处理飞书多维表格架构评审。",
            source={"root_id": "agy-t3", "path": "p", "line": 1},
            message_id="m1", request_id="r1",
        )
        AUDIT.add_candidates(msg_agy, inventory, matcher, set(), candidates, args)
        self.assertEqual(candidates.items(), [])
        msg_claude = AUDIT.MessageRecord(
            host="claude", session_id="s2", timestamp="2026-01-02T05:01:00Z",
            text="请帮我处理飞书多维表格架构评审。",
            source={"root_id": "claude-runtime", "path": "p2", "line": 1},
            message_id="m2", request_id="r2",
        )
        AUDIT.add_candidates(msg_claude, inventory, matcher, set(), candidates, args)
        self.assertEqual(len(candidates.items()), 1)


    def test_claude_empty_queued_prompt_remains_unmapped_boundary(self) -> None:
        self.write_jsonl(self.codex / "sample.jsonl", [])
        self.write_jsonl(self.telemetry / "sample.jsonl", [])
        rows = [
            {"type": "user", "uuid": "u1", "promptId": "p1", "sessionId": "queued-empty",
             "timestamp": "2026-01-02T00:00:00Z", "message": {"content": "Initial request"}},
            {"type": "attachment", "uuid": "queued", "parentUuid": "u1",
             "sessionId": "queued-empty", "attachment": {
                 "type": "queued_command", "commandMode": "prompt", "prompt": "",
             }},
            {"type": "assistant", "uuid": "call1", "parentUuid": "queued", "sessionId": "queued-empty",
             "timestamp": "2026-01-02T00:00:02Z", "message": {"content": [
                 {"type": "tool_use", "name": "Skill", "id": "queued-empty-call", "input": {"skill": "beta-skill"}}
             ]}},
        ]
        self.write_jsonl(self.claude / "sample.jsonl", rows)
        summary = self.run_audit()
        self.assertEqual(summary["warnings"]["unmapped_request_count"], 1)

    def test_codex_list_command_with_windows_backslashes_counts_skill_read(self) -> None:
        self.write_jsonl(self.claude / "sample.jsonl", [])
        self.write_jsonl(self.telemetry / "sample.jsonl", [])
        rows = [
            {"type": "session_meta", "payload": {"id": "win-list-cmd", "cwd": "D:\\project"}},
            {"timestamp": "2026-01-02T00:00:00Z", "type": "event_msg", "payload": {
                "type": "item_completed", "turn_id": "turn-1",
                "item": {"type": "UserMessage", "id": "msg-1", "content": [
                    {"type": "text", "text": "请按 beta-skill 检查这份材料"}
                ]}
            }},
            {"timestamp": "2026-01-02T00:00:01Z", "type": "event_msg", "payload": {
                "type": "item_completed", "turn_id": "turn-1",
                "item": {
                    "type": "CommandExecution",
                    "id": "exec-1",
                    "status": "completed",
                    "exit_code": 0,
                    "command": [
                        "C:\\Windows\\System32\\WindowsPowerShell\\v1.0\\powershell.exe",
                        "-Command",
                        "$sk='C:\\skills'; Get-Content \"$sk\\beta-skill\\SKILL.md\" -Encoding UTF8",
                    ],
                },
            }},
        ]
        self.write_jsonl(self.codex / "sample.jsonl", rows)
        summary = self.run_audit()
        self.assertIn("beta-skill", summary["usage_evidence"])
        self.assertEqual(summary["classifications"]["疑似漏用"], [])

    def test_t3_server_error_recovery_wrapper_is_stripped_before_candidate_matching(self) -> None:
        self.write_jsonl(self.claude / "sample.jsonl", [])
        self.write_jsonl(self.telemetry / "sample.jsonl", [])
        rows = [
            {"type": "session_meta", "payload": {"id": "t3-err-wrap", "cwd": "D:\\project"}},
            {"timestamp": "2026-01-02T00:00:00Z", "type": "event_msg", "payload": {
                "type": "item_completed", "turn_id": "turn-1",
                "item": {"type": "UserMessage", "id": "msg-1", "content": [{"type": "text", "text": (
                    "Note: T3 Code stopped your previous turn because of a server error, not because of the user. "
                    "A tool call mentioning beta-skill was cut short.\n\nNote: the T3 server restarted."
                )}]}
            }},
            {"timestamp": "2026-01-02T00:00:05Z", "type": "event_msg", "payload": {
                "type": "item_completed", "turn_id": "turn-2",
                "item": {"type": "UserMessage", "id": "msg-2", "content": [{"type": "text", "text": (
                    "Note: T3 Code stopped your previous turn because of a server error, not because of the user. "
                    "A tool call mentioning beta-skill was cut short.\n\nUser message:\n继续"
                )}]}
            }},
        ]
        self.write_jsonl(self.codex / "sample.jsonl", rows)
        summary = self.run_audit()
        self.assertEqual(summary["classifications"]["疑似漏用"], [])

if __name__ == "__main__":
    unittest.main()

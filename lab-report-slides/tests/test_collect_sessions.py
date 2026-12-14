import json
import os
import sys
import tempfile
import unittest
from argparse import Namespace
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import collect_sessions  # noqa: E402


class CollectSessionsTests(unittest.TestCase):
    def test_explicit_report_interval_preserves_timezone_and_rejects_bad_bounds(self):
        args = Namespace(mode="today", date=None, since="2026-11-06T18:00:00+08:00",
                         until="2026-11-10T10:00:00+08:00")
        start, end, target, mode = collect_sessions.collection_window(args)
        self.assertEqual((start.isoformat(), end.isoformat(), target, mode),
                         (args.since, args.until, "2026-11-10", "interval"))
        for changes in ({"until": args.since}, {"until": "invalid"},
                        {"since": None}, {"date": "2026-11-10"}):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                collect_sessions.collection_window(Namespace(**(vars(args) | changes)))

    def test_report_interval_defaults_to_collection_time(self):
        before = datetime.now(collect_sessions.LOCAL_TZ)
        _, end, _, mode = collect_sessions.collection_window(
            Namespace(mode="today", date=None, since="2026-11-01T00:00:00+08:00"))
        self.assertLessEqual(before, end)
        self.assertLessEqual(end, datetime.now(collect_sessions.LOCAL_TZ))
        self.assertEqual(mode, "interval")

    def test_date_only_report_boundary_starts_at_local_midnight(self):
        args = Namespace(mode="today", date=None, since="2026-11-09", until="2026-11-10")
        start, end, _, _ = collect_sessions.collection_window(args)
        self.assertEqual(start.isoformat(), "2026-11-09T00:00:00+08:00")
        self.assertEqual(end.isoformat(), "2026-11-10T00:00:00+08:00")

    def test_report_interval_collects_gap_days_and_filters_both_endpoints(self):
        with tempfile.TemporaryDirectory() as temp:
            base = Path(temp)
            codex, claude = base / "codex", base / "claude"
            path = codex / "sessions" / "2026" / "11" / "06" / "rollout-gap.jsonl"
            path.parent.mkdir(parents=True)
            lines = [{"type": "session_meta", "payload": {"id": "gap", "cwd": str(base)}}]
            for stamp, message in [
                ("2026-11-06T17:59:59+08:00", "旧汇报已有结果"),
                ("2026-11-06T18:00:00+08:00", "截止边界后的实验"),
                ("2026-11-07T12:00:00+08:00", "间隔日形成测量结论"),
                ("2026-11-09T12:00:00+08:00", "昨日完成实施方案"),
                ("2026-11-10T09:59:59+08:00", "本次截止前完成测试"),
                ("2026-11-10T10:00:00+08:00", "本次截止之后的工作"),
            ]:
                lines.append({"type": "event_msg", "timestamp": stamp,
                              "payload": {"type": "agent_message", "message": message}})
            path.write_text("\n".join(json.dumps(x) for x in lines), encoding="utf-8")
            args = Namespace(mode="today", date=None, since="2026-11-06T18:00:00+08:00",
                             until="2026-11-10T10:00:00+08:00", codex_root=str(codex),
                             claude_root=str(claude), scan_fallback=False)
            result = collect_sessions.collect(args)
            self.assertEqual(result["mode"], "interval")
            self.assertEqual(result["window"], {"start": args.since, "end": args.until})
            messages = {x["text"] for s in result["sessions"] for x in s["events"]}
            self.assertEqual(messages, {"截止边界后的实验", "间隔日形成测量结论",
                                        "昨日完成实施方案", "本次截止前完成测试"})

    def test_resumed_old_codex_sessions_use_index_or_mtime_then_event_window(self):
        with tempfile.TemporaryDirectory() as temp:
            base = Path(temp)
            start, end, _ = collect_sessions.local_window("today", "2026-09-09")
            paths = {}
            for session_id, modified, timestamp in (
                ("indexed-old", 1, start.isoformat()),
                ("unindexed-old", end.timestamp() + 60, start.isoformat()),
                ("stale-old", 1, "2026-09-07T00:00:00Z"),
                ("recent-mtime-only", end.timestamp(), end.isoformat()),
            ):
                path = base / "sessions" / "2026" / "09" / "07" / f"rollout-{session_id}.jsonl"
                path.parent.mkdir(parents=True, exist_ok=True)
                lines = [
                    {"type": "session_meta", "payload": {"id": session_id}},
                    {"type": "event_msg", "timestamp": timestamp,
                     "payload": {"type": "agent_message", "message": "完成功率测试"}},
                ]
                path.write_text("\n".join(json.dumps(line) for line in lines), encoding="utf-8")
                os.utime(path, (modified, modified))
                paths[session_id] = path
            (base / "session_index.jsonl").write_text(json.dumps(
                {"id": "indexed-old", "updated_at": start.isoformat()}), encoding="utf-8")
            candidates = collect_sessions.codex_session_files(base, start, end)
            self.assertEqual(set(candidates), {paths[key] for key in (
                "indexed-old", "unindexed-old", "recent-mtime-only")})
            args = type("Args", (), {"mode": "today", "date": "2026-09-09",
                                     "codex_root": str(base), "claude_root": str(base / "missing"),
                                     "scan_fallback": False})()
            result = collect_sessions.collect(args)
            self.assertEqual({record["id"] for record in result["sessions"]},
                             {"indexed-old", "unindexed-old"})

    def test_incomplete_index_does_not_exclude_previous_day_codex_session(self):
        with tempfile.TemporaryDirectory() as temp:
            base = Path(temp)
            start, end, _ = collect_sessions.local_window("today", "2026-09-09")
            path = base / "sessions" / "2026" / "09" / "08" / "rollout-missing-index.jsonl"
            path.parent.mkdir(parents=True)
            path.write_text(json.dumps({"type": "event_msg", "timestamp": start.isoformat(),
                                       "payload": {"type": "user_message", "message": "继续实验测试"}}),
                            encoding="utf-8")
            os.utime(path, (start.timestamp(), start.timestamp()))
            (base / "session_index.jsonl").write_text(json.dumps(
                {"id": "another-session", "updated_at": start.isoformat()}), encoding="utf-8")
            self.assertEqual(collect_sessions.codex_session_files(base, start, end), [path])

    def test_powershell_quoted_image_paths_are_individual_candidates(self):
        self.assertEqual(collect_sessions.candidate_paths(r"'D:\work\plot one.png' and 'D:\work\photo.jpg'"),
                         [r"D:\work\plot one.png", r"D:\work\photo.jpg"])

    def test_extracts_separate_windows_paths_and_preserves_unc(self):
        first = r"C:\project\run1\ber.png"
        second = r"D:\project\run2\evm.png"
        unc = r"\\server\share\bench photo.jpg"
        self.assertEqual(collect_sessions.candidate_paths(f"结果 {first} 和 {second}，台架 {unc}"),
                         [first, second, unc])

    def test_markdown_images_with_spaces_and_relative_paths(self):
        text = r'![curve](C:\my project\ber plot.png) ![bench](<\\server\share\setup photo.jpg>) ![result](results/foo.png "BER")'
        self.assertEqual(collect_sessions.candidate_paths(text),
                         [r"C:\my project\ber plot.png", r"\\server\share\setup photo.jpg", "results/foo.png"])
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            image = root / "results" / "foo.png"
            image.parent.mkdir()
            image.write_bytes(b"original")
            start, end, _ = collect_sessions.local_window("today", "2026-07-15")
            records = [{"cwd": str(root), "project": "demo",
                        "artifact_candidates": collect_sessions.candidate_paths("![result](results/foo.png)")}]
            assets = collect_sessions.discover_assets(records, start, end, False, 0, 0)
            self.assertEqual([a["path"] for a in assets], [str(image.resolve())])

    def test_remote_markdown_and_bare_urls_are_not_local_assets(self):
        self.assertEqual(collect_sessions.candidate_paths(
            '![remote](https://host/path/plot.png) https://host/another/plot.jpg ![local](results/local.png)'),
            ["results/local.png"])

    def test_supplements_each_project_and_experiment_without_changing_sources(self):
        with tempfile.TemporaryDirectory() as temp:
            base = Path(temp)
            start, end, _ = collect_sessions.local_window("today", "2026-07-15")
            images = [base / "a" / "run1" / "spectrum.png",
                      base / "a" / "run2" / "ber.png", base / "b" / "evm.png"]
            for path in images:
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(b"original")
                os.utime(path, (start.timestamp(), start.timestamp()))
            records = [{"cwd": str(base / name), "project": name,
                        "artifact_candidates": [str(images[0])] if name == "a" else []}
                       for name in ("a", "b")]
            assets = collect_sessions.discover_assets(records, start, end, True, 3, 20)
            self.assertEqual({a["path"] for a in assets}, {str(p) for p in images})
            self.assertEqual({a["project"] for a in assets}, {"a", "b"})
            self.assertTrue(all(a["status"] == "unverified" for a in assets))
            for path in images:
                self.assertEqual(path.read_bytes(), b"original")
                self.assertEqual(path.stat().st_mtime, start.timestamp())

    def test_old_platform_images_are_context_and_old_curves_are_excluded(self):
        with tempfile.TemporaryDirectory() as temp:
            base = Path(temp)
            start, end, _ = collect_sessions.local_window("today", "2026-07-15")
            for name in ("bench_photo.jpg", "old_ber.png", "manual.jpg"):
                path = base / name
                path.write_bytes(b"image")
                os.utime(path, (1, 1))
            records = [{"cwd": str(base), "project": "demo", "artifact_candidates": []}]
            assets = collect_sessions.discover_assets(records, start, end, True, 3, 20,
                                                      context_images=[str(base / "manual.jpg")])
            self.assertEqual({Path(a["path"]).name for a in assets}, {"bench_photo.jpg", "manual.jpg"})
            self.assertTrue(all(a["period"] == "context" and a["role"] == "platform_context" for a in assets))

    def test_scan_budget_is_shared_deterministically_between_roots(self):
        with tempfile.TemporaryDirectory() as temp:
            base = Path(temp)
            start, end, _ = collect_sessions.local_window("today", "2026-07-15")
            records = []
            for name in ("b", "a"):
                root = base / name
                root.mkdir()
                records.append({"cwd": str(root), "project": name})
                for index in range(5):
                    path = root / f"{index}.png"
                    path.write_bytes(b"image")
                    os.utime(path, (start.timestamp(), start.timestamp()))
            assets = collect_sessions.discover_assets(records, start, end, True, 3, 2)
            self.assertEqual([(a["project"], Path(a["path"]).name) for a in assets], [("a", "0.png"), ("b", "0.png")])
            self.assertEqual(collect_sessions.discover_assets(records, start, end, True, 0, 20), [])

    def test_injected_asset_paths_and_secrets_are_not_candidates(self):
        text = '<INSTRUCTIONS>image /private/rules.png</INSTRUCTIONS> result /project/ber.png'
        self.assertEqual(collect_sessions.clean_artifact_paths({"text": text}), ["/project/ber.png"])
        self.assertEqual(collect_sessions.clean_artifact_paths({"text": 'api_key=/private/token.png'}), [])

    def test_project_filter_includes_children_but_not_prefix_siblings(self):
        with tempfile.TemporaryDirectory() as temp:
            base = Path(temp)
            project = base / "project"
            def parse_fixture(path, start, end, sessions):
                for index, root in enumerate((project, project / "run1", base / "project-other")):
                    record = collect_sessions.session_record(str(index), "codex", path)
                    record.update(cwd=str(root), project=root.name)
                    record["events"] = [{"timestamp": start.isoformat(), "role": "user", "text": "测试结果"}]
                    sessions[str(index)] = record
            args = type("Args", (), {"mode": "today", "date": "2026-07-15", "codex_root": str(base),
                                     "claude_root": str(base), "project_root": str(project), "scan_fallback": False})()
            with patch.object(collect_sessions, "codex_session_files", return_value=[base / "fixture.jsonl"]), \
                 patch.object(collect_sessions, "parse_codex_file", side_effect=parse_fixture):
                result = collect_sessions.collect(args)
            self.assertEqual({r["cwd"] for r in result["sessions"]}, {str(project), str(project / "run1")})

    def test_explicit_asset_root_is_scanned_without_broadening_session_root(self):
        with tempfile.TemporaryDirectory() as temp:
            base = Path(temp)
            start, end, _ = collect_sessions.local_window("today", "2026-07-15")
            image = base / "spectrum.png"
            image.write_bytes(b"image")
            os.utime(image, (start.timestamp(), start.timestamp()))
            assets = collect_sessions.discover_assets([], start, end, True, 3, 10, asset_roots=[str(base)])
            self.assertEqual([a["path"] for a in assets], [str(image)])

    def test_collects_local_day_and_merges_child_agent(self):
        with tempfile.TemporaryDirectory() as temp:
            base = Path(temp)
            codex = base / "codex"
            claude = base / "claude"
            (codex / "sessions" / "2026" / "07" / "15").mkdir(parents=True)
            (claude / "projects" / "demo").mkdir(parents=True)
            project = base / "project"
            project.mkdir()
            asset = project / "spectrum.png"
            asset.write_bytes(b"png-placeholder")

            root_lines = [
                {"type": "session_meta", "timestamp": "2026-07-14T16:00:00Z", "payload": {"id": "root-1", "cwd": str(project)}},
                {"type": "event_msg", "timestamp": "2026-07-15T01:00:00Z", "payload": {"type": "user_message", "message": "完成功率测试"}},
                {"type": "response_item", "timestamp": "2026-07-15T01:02:00Z", "payload": {"type": "message", "role": "assistant", "content": [{"type": "output_text", "text": f"结果见 {asset}"}]}},
            ]
            child_lines = [
                {"type": "session_meta", "timestamp": "2026-07-14T16:01:00Z", "payload": {"id": "child-1", "parent_thread_id": "root-1", "cwd": str(project), "thread_source": "subagent"}},
                {"type": "event_msg", "timestamp": "2026-07-15T02:00:00Z", "payload": {"type": "agent_message", "message": "已定位低频噪声峰"}},
            ]
            (codex / "sessions" / "2026" / "07" / "15" / "rollout-root.jsonl").write_text("\n".join(json.dumps(x) for x in root_lines), encoding="utf-8")
            (codex / "sessions" / "2026" / "07" / "15" / "rollout-child.jsonl").write_text("\n".join(json.dumps(x) for x in child_lines), encoding="utf-8")
            claude_lines = [
                {"type": "user", "timestamp": "2026-07-15T03:00:00+08:00", "sessionId": "claude-1", "cwd": str(project), "message": {"role": "user", "content": [{"type": "text", "text": "记录测试结论"}]}},
                {"type": "assistant", "timestamp": "2026-07-15T03:01:00+08:00", "sessionId": "claude-1", "cwd": str(project), "message": {"role": "assistant", "content": [{"type": "text", "text": "已生成测试脚本"}]}},
            ]
            (claude / "projects" / "demo" / "claude-1.jsonl").write_text("\n".join(json.dumps(x) for x in claude_lines), encoding="utf-8")

            args = type("Args", (), {"mode": "today", "date": "2026-07-15", "codex_root": str(codex), "claude_root": str(claude), "scan_fallback": True})()
            result = collect_sessions.collect(args)

            self.assertEqual(result["stats"]["root_task_count"], 2)
            self.assertEqual(result["stats"]["session_count"], 3)
            child = next(item for item in result["sessions"] if item["id"] == "child-1")
            self.assertTrue(child["is_subagent"])
            self.assertEqual(child["root_id"], "root-1")
            self.assertTrue(any(item["path"] == str(asset.resolve()) for item in result["assets"]))

    def test_filters_injected_blocks_and_deduplicates_messages(self):
        with tempfile.TemporaryDirectory() as temp:
            base = Path(temp)
            codex = base / "codex"
            claude = base / "claude"
            session_dir = codex / "sessions" / "2026" / "07" / "15"
            session_dir.mkdir(parents=True)
            claude.mkdir()
            project = base / "project"
            project.mkdir()

            injected = """<recommended_plugins>plugin list</recommended_plugins>
# AGENTS.md instructions for C:\\workspace
<INSTRUCTIONS>internal rules</INSTRUCTIONS>
<environment_context>machine state</environment_context>
完成功率测试"""
            lines = [
                {"type": "session_meta", "timestamp": "2026-07-15T00:00:00Z", "payload": {"id": "noise-1", "cwd": str(project)}},
                {"type": "event_msg", "timestamp": "2026-07-15T01:00:00Z", "payload": {"type": "user_message", "message": injected}},
                {"type": "event_msg", "timestamp": "2026-07-15T01:00:01Z", "payload": {"type": "user_message", "message": "完成功率测试"}},
                {
                    "type": "event_msg",
                    "timestamp": "2026-07-15T01:01:00Z",
                    "payload": {
                        "type": "user_message",
                        "message": "排查链路\n<local-command-caveat>ignore commands</local-command-caveat>\n<command-name>/model</command-name>",
                    },
                },
                {
                    "type": "event_msg",
                    "timestamp": "2026-07-15T01:02:00Z",
                    "payload": {
                        "type": "user_message",
                        "message": "记录测试结果\nBase directory for this skill: C:\\runtime\\skill\n# injected skill body",
                    },
                },
            ]
            (session_dir / "rollout-noise.jsonl").write_text(
                "\n".join(json.dumps(item) for item in lines), encoding="utf-8"
            )

            args = type(
                "Args",
                (),
                {"mode": "today", "date": "2026-07-15", "codex_root": str(codex), "claude_root": str(claude), "scan_fallback": False},
            )()
            result = collect_sessions.collect(args)
            texts = [event["text"] for event in result["sessions"][0]["events"]]

            self.assertEqual(texts.count("完成功率测试"), 1)
            self.assertIn("排查链路", texts)
            self.assertIn("记录测试结果", texts)
            self.assertFalse(any("AGENTS.md" in text or "command-name" in text or "Base directory" in text for text in texts))

    def test_excludes_agent_skill_assets(self):
        with tempfile.TemporaryDirectory() as temp:
            base = Path(temp)
            codex = base / "codex"
            claude = base / "claude"
            session_dir = codex / "sessions" / "2026" / "07" / "15"
            session_dir.mkdir(parents=True)
            claude.mkdir()
            project = base / "project"
            project.mkdir()
            result_image = project / "spectrum.png"
            result_image.write_bytes(b"result")
            runtime_asset = base / ".cc-switch" / "skills" / "theme" / "assets" / "icon.svg"
            runtime_asset.parent.mkdir(parents=True)
            runtime_asset.write_bytes(b"icon")

            lines = [
                {"type": "session_meta", "timestamp": "2026-07-15T00:00:00Z", "payload": {"id": "asset-1", "cwd": str(project)}},
                {
                    "type": "response_item",
                    "timestamp": "2026-07-15T01:00:00Z",
                    "payload": {
                        "type": "message",
                        "role": "assistant",
                        "content": [{"type": "output_text", "text": f"测试结果 {result_image}; 界面图标 {runtime_asset}"}],
                    },
                },
            ]
            (session_dir / "rollout-assets.jsonl").write_text(
                "\n".join(json.dumps(item) for item in lines), encoding="utf-8"
            )

            args = type(
                "Args",
                (),
                {"mode": "today", "date": "2026-07-15", "codex_root": str(codex), "claude_root": str(claude), "scan_fallback": False},
            )()
            result = collect_sessions.collect(args)
            paths = {item["path"] for item in result["assets"]}

            self.assertIn(str(result_image.resolve()), paths)
            self.assertNotIn(str(runtime_asset.resolve()), paths)

    def test_cursor_transcripts_keep_requests_and_final_answers_in_turn_order(self):
        with tempfile.TemporaryDirectory() as temp:
            base = Path(temp)
            workspace = base / "work 目录"
            workspace.mkdir()
            folder = collect_sessions.cursor_slug(str(workspace.resolve()))
            session = base / "cursor" / "projects" / folder / "agent-transcripts" / "main-1"
            (session / "subagents").mkdir(parents=True)

            def user(text):
                return {"role": "user", "message": {"content": [{"type": "text", "text": text}]}}

            def assistant(text, tool=False):
                content = [{"type": "text", "text": text}]
                if tool:
                    content.append({"type": "tool_use", "name": "Shell", "input": {"command": "dir"}})
                return {"role": "assistant", "message": {"content": content}}

            stamp = "<timestamp>Thursday, Nov 12, 2026, 5:57 AM (UTC-7)</timestamp>\n"
            lines = [
                user("<user_info>\nWorkspace Path: hidden\n</user_info>\n" + stamp
                     + "<user_query>\n帮我做今天的汇报\n</user_query>"),
                assistant("正在读取项目记录", tool=True),
                assistant("完成总览草稿"),
                {"type": "turn_ended", "status": "success"},
                user(stamp + "<user_query>\n继续做展开页\n</user_query>"),
                assistant("已生成汇报文件"),
                {"type": "turn_ended", "status": "success"},
                user("<timestamp>Friday, Nov 13, 2026, 9:00 AM (UTC-7)</timestamp>\n"
                     "<user_query>\n窗口之后的请求\n</user_query>"),
                assistant("窗口之后的回答"),
            ]
            main_path = session / "main-1.jsonl"
            main_path.write_text("\n".join(json.dumps(x, ensure_ascii=False) for x in lines), encoding="utf-8")
            sub_path = session / "subagents" / "sub-1.jsonl"
            sub_path.write_text("\n".join(json.dumps(x, ensure_ascii=False) for x in (
                user("核对图片来源"), assistant("图片来源已核对"))), encoding="utf-8")
            inside = datetime.fromisoformat("2026-11-12T21:30:00+08:00").timestamp()
            for path in (main_path, sub_path):
                os.utime(path, (inside, inside))

            args = Namespace(mode="today", date=None, since="2026-11-12T20:00:00+08:00",
                             until="2026-11-12T23:00:00+08:00", codex_root=str(base / "codex"),
                             claude_root=str(base / "claude"), cursor_root=str(base / "cursor"),
                             scan_fallback=False)
            records = {record["id"]: record for record in collect_sessions.collect(args)["sessions"]}

            main = records["main-1"]
            self.assertEqual([(event["role"], event["text"]) for event in main["events"]],
                             [("user", "帮我做今天的汇报"), ("assistant", "完成总览草稿"),
                              ("user", "继续做展开页"), ("assistant", "已生成汇报文件")])
            self.assertEqual(main["events"][0]["timestamp"], "2026-11-12T20:57:00+08:00")
            self.assertEqual(main["platform"], "cursor")
            self.assertEqual(Path(main["cwd"]).resolve(), workspace.resolve())
            self.assertEqual(main["project"], workspace.name)
            sub = records["sub-1"]
            self.assertEqual((sub["parent_id"], sub["root_id"], sub["is_subagent"]), ("main-1", "main-1", True))
            self.assertEqual([event["text"] for event in sub["events"]], ["核对图片来源", "图片来源已核对"])

    def test_cursor_folder_name_shared_by_two_workspaces_stays_unresolved(self):
        with tempfile.TemporaryDirectory() as temp:
            base = Path(temp).resolve()
            (base / "link").mkdir()
            (base / "link 多流").mkdir()
            folder = collect_sessions.cursor_slug(str(base / "link"))
            self.assertIsNone(collect_sessions.cursor_workspace(folder))

    def test_callers_without_cursor_root_keep_codex_and_claude_only(self):
        with tempfile.TemporaryDirectory() as temp:
            base = Path(temp)
            args = Namespace(mode="today", date="2026-11-12", codex_root=str(base / "codex"),
                             claude_root=str(base / "claude"), scan_fallback=False)
            with patch.object(collect_sessions, "cursor_session_files") as finder:
                collect_sessions.collect(args)
            finder.assert_not_called()

    def test_chinese_labelled_secrets_and_their_bare_repeats_are_redacted(self):
        with tempfile.TemporaryDirectory() as temp:
            base = Path(temp)
            path = base / "codex" / "sessions" / "2026" / "11" / "12" / "rollout-secret.jsonl"
            path.parent.mkdir(parents=True)
            secret = "Lab2026demo"
            lines = [
                {"type": "session_meta", "payload": {"id": "secret", "cwd": str(base)}},
                {"type": "event_msg", "timestamp": "2026-11-12T03:31:00Z",
                 "payload": {"type": "user_message",
                             "message": f"公用账号：lab-demo\n登录密码：{secret}\n帮我找个地方记录"}},
                {"type": "event_msg", "timestamp": "2026-11-12T03:32:00Z",
                 "payload": {"type": "agent_message",
                             "message": f"已记录结果。\n| 账号 | 登录信息 |\n| lab-demo | {secret} |"}},
            ]
            path.write_text("\n".join(json.dumps(x, ensure_ascii=False) for x in lines), encoding="utf-8")
            args = Namespace(mode="today", date="2026-11-12", codex_root=str(base / "codex"),
                             claude_root=str(base / "claude"), scan_fallback=False)
            texts = [event["text"] for event in collect_sessions.collect(args)["sessions"][0]["events"]]

            self.assertEqual(len(texts), 2)
            self.assertFalse(any(secret in text for text in texts))
            self.assertIn("公用账号：lab-demo", texts[0])
            self.assertIn("密码=[REDACTED]", texts[0])
            self.assertIn("lab-demo | [REDACTED]", texts[1])

    def test_escaped_backslashes_and_incomplete_unc_fragments_are_ignored(self):
        noise = (
            r"\\${batch}\\contact-sheet.png "
            r"\\01_report.pdf "
            r"\\&pairs\\main.pdf "
            r"\\(R1\\)\\plot.png "
            r"\\host\\double_sep.png "
            r"\\\server\share\triple.png "
            r"\/unreachable-host/share/mixed.png "
            r"valid \\server\share\bench photo.jpg "
            r"\\10.0.0.5\data\run1\plot.png "
            r"\\server\share/mixed1.png "
            r"\\server/share/mixed2.png "
            r"\\?\UNC\server\share\result.png "
            r"\\中文主机\Lab's Share\curve.png "
            r"and \\?\Z:\workspace\extended.png"
        )
        self.assertEqual(
            collect_sessions.candidate_paths(noise),
            [
                r"\\server\share\bench photo.jpg",
                r"\\10.0.0.5\data\run1\plot.png",
                r"\\server\share/mixed1.png",
                r"\\server/share/mixed2.png",
                r"\\?\UNC\server\share\result.png",
                r"\\中文主机\Lab's Share\curve.png",
                r"\\?\Z:\workspace\extended.png",
            ],
        )

    def test_discover_assets_and_project_filter_never_resolve_disallowed_unc_paths(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            image = root / "results" / "ber.png"
            image.parent.mkdir()
            image.write_bytes(b"png")
            start, end, _ = collect_sessions.local_window("today", "2026-07-15")
            records = [
                {
                    "cwd": str(root),
                    "project": "demo",
                    "artifact_candidates": [
                        r"\\unreachable-host\share\bench.jpg",
                        "//unreachable-host/share/plot.png",
                        r"\/unreachable-host/share/mixed1.png",
                        r"/\unreachable-host\share\mixed2.png",
                        r"\\?\UNC\unreachable-host\share\img.png",
                        str(root / "report.pdf"),
                        "results/data.csv",
                        str(image),
                        str(image),
                    ],
                },
                {
                    "cwd": r"\/unreachable-host/share/project",
                    "project": "remote",
                    "artifact_candidates": ["results/plot.png"],
                },
            ]
            real_resolve = Path.resolve

            def spy_resolve(path_obj: Path, *args, **kwargs) -> Path:
                if "unreachable-host" in str(path_obj):
                    self.fail(f"Disallowed UNC path reached Path.resolve: {path_obj}")
                return real_resolve(path_obj, *args, **kwargs)

            with patch.object(Path, "resolve", new=spy_resolve), patch.object(
                collect_sessions,
                "normalize_path",
                wraps=collect_sessions.normalize_path,
            ) as mocked_normalize:
                assets = collect_sessions.discover_assets(records, start, end, True, 3, 20)
            self.assertEqual([a["path"] for a in assets], [str(image.resolve())])
            self.assertEqual(mocked_normalize.call_count, 1)

            # Explicit UNC --project-root allows same-share sessions and assets,
            # while blocking other hosts and other shares from Path.resolve().
            unc_root = r"\\allowed-host\allowed-share\proj"
            fake_root = (root / "allowed-proj").resolve()
            sub_dir = fake_root / "sub"
            sub_dir.mkdir(parents=True)
            abs_img = sub_dir / "abs.png"
            rel_img = sub_dir / "rel.png"
            scanned_img = sub_dir / "scanned.png"
            for img_path in (abs_img, rel_img, scanned_img):
                img_path.write_bytes(b"png")
                os.utime(img_path, (start.timestamp(), start.timestamp()))

            def parse_unc_fixture(path, _start, _end, sessions):
                for sid, cwd, cands in (
                    ("same-share", r"\\allowed-host\allowed-share\proj\sub",
                     [r"\\allowed-host\allowed-share\proj\sub\abs.png", "rel.png",
                      r"\\blocked-host\other-share\evil.png",
                      r"\\allowed-host\other-share\other.png"]),
                    ("other-host", r"\\blocked-host\other-share\proj", []),
                    ("other-share", r"\\allowed-host\other-share\proj", []),
                    ("mixed-other", r"\/blocked-host/other-share/proj", []),
                ):
                    rec = collect_sessions.session_record(sid, "codex", path)
                    rec.update(cwd=cwd, project=sid)
                    rec["events"] = [{"timestamp": start.isoformat(), "role": "user", "text": "完成测试"}]
                    rec["artifact_candidates"] = cands
                    sessions[sid] = rec

            def fake_resolve(path_obj: Path, *args, **kwargs) -> Path:
                raw_text = str(path_obj)
                lowered = raw_text.replace("/", "\\").lower()
                if "blocked-host" in lowered or "other-share" in lowered:
                    self.fail(f"Disallowed UNC path reached Path.resolve: {path_obj}")
                if lowered.startswith(r"\\allowed-host\allowed-share\proj"):
                    suffix = raw_text.replace("/", "\\")[len(unc_root):].lstrip("\\")
                    return fake_root / suffix if suffix else fake_root
                return real_resolve(path_obj, *args, **kwargs)

            args = Namespace(
                mode="today",
                date="2026-07-15",
                codex_root=str(root),
                claude_root=str(root),
                project_root=unc_root,
                scan_fallback=True,
                scan_seconds=3.0,
                scan_files=20,
            )
            with patch.object(Path, "resolve", new=fake_resolve), \
                 patch.object(collect_sessions, "codex_session_files", return_value=[root / "f.jsonl"]), \
                 patch.object(collect_sessions, "parse_codex_file", side_effect=parse_unc_fixture):
                result = collect_sessions.collect(args)
            self.assertEqual([item["id"] for item in result["sessions"]], ["same-share"])
            self.assertEqual(
                {item["path"] for item in result["assets"]},
                {str(abs_img), str(rel_img), str(scanned_img)},
            )

    def test_large_payloads_mixed_base64_and_cross_message_secrets_are_preserved(self):
        with tempfile.TemporaryDirectory() as temp:
            base = Path(temp)
            codex = base / "codex"
            claude = base / "claude"
            session_dir = codex / "sessions" / "2026" / "11" / "12"
            session_dir.mkdir(parents=True)
            claude.mkdir()
            project = base / "project"
            project.mkdir()
            img = project / "results" / "ber.png"
            img.parent.mkdir()
            img.write_bytes(b"png")

            tail_secret = "TailSecret2026"
            sibling_secret = "SiblingSecret99"
            nul_secret = "NulSecret88"
            mixed_base64 = "data:text/plain;charset=utf-8;BaSe64," + ("A" * 50_000) + f"\n![curve]({img})"
            empty_mime_base64 = "data:;base64," + ("C" * 50_000) + f"\n![curve2]({img})"
            long_msg = ("padding line\n" * 3_500) + f"密码：{tail_secret}"
            long_bearer = "Bearer " + ("B+/~=" * 8_000) + " 完成功率测试"

            lines = [
                {"type": "session_meta", "payload": {"id": "big-1", "cwd": str(project)}},
                {"type": "event_msg", "timestamp": "2026-11-12T03:00:00Z",
                 "payload": {"type": "user_message", "message": long_msg}},
                {"type": "response_item", "timestamp": "2026-11-12T03:01:00Z",
                 "payload": {
                     "type": "function_call_output",
                     "note": f"口令：{sibling_secret} 密\x00码：Nul\x00Secret88",
                     "output": mixed_base64,
                 }},
                {"type": "event_msg", "timestamp": "2026-11-12T03:02:00Z",
                 "payload": {"type": "agent_message", "message": f"{long_bearer} {tail_secret} {sibling_secret} {nul_secret}"}},
            ]
            (session_dir / "rollout-big.jsonl").write_text(
                "\n".join(json.dumps(item, ensure_ascii=False) for item in lines),
                encoding="utf-8",
            )
            # Session whose only evidence is a mixed data-URI + markdown image string.
            only_img_lines = [
                {"type": "session_meta", "payload": {"id": "img-only", "cwd": str(project)}},
                {"type": "response_item", "timestamp": "2026-11-12T03:03:00Z",
                 "payload": {"type": "function_call_output", "output": empty_mime_base64}},
            ]
            (session_dir / "rollout-img-only.jsonl").write_text(
                "\n".join(json.dumps(item, ensure_ascii=False) for item in only_img_lines),
                encoding="utf-8",
            )

            args = Namespace(
                mode="today",
                date="2026-11-12",
                codex_root=str(codex),
                claude_root=str(claude),
                scan_fallback=False,
            )
            result = collect_sessions.collect(args)
            by_id = {record["id"]: record for record in result["sessions"]}
            self.assertIn("big-1", by_id)
            self.assertIn("img-only", by_id)
            self.assertIn(str(img), by_id["big-1"]["artifact_candidates"])
            self.assertIn(str(img), by_id["img-only"]["artifact_candidates"])
            assistant_text = next(e["text"] for e in by_id["big-1"]["events"] if e["role"] == "assistant")
            self.assertIn("Bearer [REDACTED_TOKEN]", assistant_text)
            self.assertIn("完成功率测试", assistant_text)
            self.assertNotIn(tail_secret, assistant_text)
            self.assertNotIn(sibling_secret, assistant_text)
            self.assertNotIn(nul_secret, assistant_text)

    def test_strip_injected_text_handles_crlf_multiline_skill_dump_and_blank_lines(self):
        import time
        crlf_text = "# AGENTS.md instructions\r\n保留正文\r\nBase directory for this skill:\r\n/private/skill\r\n![hidden](/private/a.png)"
        self.assertEqual(collect_sessions.strip_injected_text(crlf_text), "保留正文")
        payload = ("\n" * 15_000) + "label: value # header"
        started = time.perf_counter()
        cleaned = collect_sessions.strip_injected_text(payload)
        elapsed = time.perf_counter() - started
        self.assertEqual(cleaned, "label: value # header")
        self.assertLess(elapsed, 0.5)


if __name__ == "__main__":
    unittest.main()

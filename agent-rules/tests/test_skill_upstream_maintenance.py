from __future__ import annotations

import contextlib
import importlib.util
import io
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch


SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "skill_upstream_maintenance.py"
SPEC = importlib.util.spec_from_file_location("skill_upstream_maintenance", SCRIPT)
assert SPEC and SPEC.loader
MODULE = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = MODULE
SPEC.loader.exec_module(MODULE)


def run_git(repo: Path, *args: str) -> str:
    completed = subprocess.run(
        ["git", "-C", str(repo), *args],
        check=True,
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    return completed.stdout.strip()


def init_repo(path: Path, git_dir_path: Path | None = None) -> None:
    path.mkdir(parents=True, exist_ok=True)
    args = ["init", "-b", "main"]
    if git_dir_path is not None:
        git_dir_path.parent.mkdir(parents=True, exist_ok=True)
        args.extend(["--separate-git-dir", str(git_dir_path)])
    run_git(path, *args)
    run_git(path, "config", "user.name", "Skill Test")
    run_git(path, "config", "user.email", "skill-test@example.com")


def commit_all(path: Path, message: str) -> str:
    run_git(path, "add", ".")
    run_git(path, "commit", "-m", message)
    return run_git(path, "rev-parse", "HEAD")


def write_skill(root: Path, name: str) -> Path:
    skill = root / name
    skill.mkdir(parents=True)
    (skill / "SKILL.md").write_text(
        f"---\nname: {name}\ndescription: test\n---\n\n# {name}\n",
        encoding="utf-8",
    )
    return skill


def write_mirrors(path: Path, mirror: Path, git_dir_path: Path) -> None:
    path.write_text(
        "\n".join(
            [
                "[[mirror]]",
                'id = "example"',
                'repo_url = "https://github.com/example/upstream.git"',
                'branch = "main"',
                f'local_path = "{mirror.as_posix()}"',
                f'git_dir_path = "{git_dir_path.as_posix()}"',
                'exposure_policy = "zero"',
                'tracked_upstream_skills = ["source-skill"]',
                'custom_wrappers = ["alpha"]',
                "",
            ]
        ),
        encoding="utf-8",
    )


def write_registry(path: Path, baseline: str, include_beta: bool = True) -> None:
    lines = [
        "schema_version = 1",
        "",
        "[[skill]]",
        'name = "alpha"',
        'status = "confirmed"',
        'last_discovery_date = "2026-07-22"',
        'last_review_date = "2026-07-22"',
        'notes = "test source"',
        "",
        "[[skill.source]]",
        'id = "example-source"',
        'mirror_id = "example"',
        'repo_url = "https://github.com/example/upstream"',
        'upstream_path = "skills/source-skill"',
        f'accepted_commit = "{baseline}"',
        'license = "MIT"',
        'baseline_kind = "exact"',
        'tracked_paths = ["SKILL.md", "scripts", "references"]',
        'license_paths = ["LICENSE"]',
        'evidence = ["fixture"]',
        'evidence_files = ["alpha/SKILL.md"]',
        'adopted = ["workflow"]',
        'excluded = ["telemetry"]',
        "",
    ]
    if include_beta:
        lines.extend(
            [
                "[[skill]]",
                'name = "beta"',
                'status = "none"',
                'last_discovery_date = "2026-07-22"',
                'last_review_date = "2026-07-22"',
                'notes = "no source"',
                "",
            ]
        )
    path.write_text("\n".join(lines), encoding="utf-8")


class SkillUpstreamMaintenanceTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.external_git_temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.external_git_root = Path(self.external_git_temp.name)
        self.skills = self.root / "skills"
        self.skills.mkdir()
        write_skill(self.skills, "alpha")
        write_skill(self.skills, "beta")
        init_repo(self.skills)
        commit_all(self.skills, "initial skills")

        self.mirror = self.root / "mirror"
        self.mirror_git_dir = self.external_git_root / "example.git"
        init_repo(self.mirror, self.mirror_git_dir)
        run_git(self.mirror, "remote", "add", "origin", "https://github.com/example/upstream.git")
        upstream = self.mirror / "skills" / "source-skill"
        (upstream / "scripts").mkdir(parents=True)
        (upstream / "references").mkdir()
        (upstream / "SKILL.md").write_text("# source\n", encoding="utf-8")
        (upstream / "scripts" / "run.py").write_text("print('v1')\n", encoding="utf-8")
        (upstream / "references" / "guide.md").write_text("v1\n", encoding="utf-8")
        (self.mirror / "README.md").write_text("v1\n", encoding="utf-8")
        (self.mirror / "LICENSE").write_text("MIT\n", encoding="utf-8")
        self.baseline = commit_all(self.mirror, "initial upstream")

        self.registry = self.root / "skill-sources.toml"
        self.mirrors = self.root / "repo-mirrors.toml"
        write_registry(self.registry, self.baseline)
        write_mirrors(self.mirrors, self.mirror, self.mirror_git_dir)

    def tearDown(self) -> None:
        self.temp.cleanup()
        self.external_git_temp.cleanup()

    def load(self):
        return MODULE.load_sources(self.registry), MODULE.load_mirrors(self.mirrors)

    def stable_mirror(self):
        text = self.mirrors.read_text(encoding="utf-8").replace(
            'branch = "main"', 'branch = "main"\ntracking = "stable_tags"')
        self.mirrors.write_text(text, encoding="utf-8")
        return self.load()

    def test_stable_health_requires_detached_tag_and_preserves_dirty_guard(self) -> None:
        skills, mirrors = self.stable_mirror()
        mirror = mirrors["example"]
        self.assertEqual(MODULE.inspect_mirror(mirror)["status"], "stable_tag_mismatch")
        run_git(self.mirror, "tag", "v1.0.0")
        run_git(self.mirror, "checkout", "--detach", "v1.0.0")
        health = MODULE.inspect_mirror(mirror)
        self.assertEqual(health["status"], "healthy")
        self.assertEqual(health["release_tag"], "v1.0.0")
        (self.mirror / "README.md").write_text("user edit\n", encoding="utf-8")
        self.assertEqual(MODULE.inspect_mirror(mirror)["status"], "dirty_mirror")

    def test_new_stable_tag_reassesses_development_review_and_locks_candidate(self) -> None:
        skills, mirrors = self.stable_mirror()
        entry = self.mirror / "skills/source-skill/SKILL.md"
        entry.write_text("# New behavior\n", encoding="utf-8")
        current = commit_all(self.mirror, "development change")
        state_path = self.root / "reports/state.json"
        MODULE.record_review(state_path, "example-source", current, self.baseline, "rejected", True)
        run_git(self.mirror, "tag", "v1.1.0")
        run_git(self.mirror, "checkout", "--detach", "v1.1.0")
        def report():
            return MODULE.build_report(skills, mirrors, self.root / "reports", "2026-11-09",
                                       state_path, skills_root=self.skills)["sources"][0]
        self.assertEqual(report()["status"], "review_required")
        MODULE.record_review(state_path, "example-source", current, self.baseline,
                             "rejected", True, release_tag="v1.1.0")
        self.assertEqual(report()["status"], "already_reviewed")
        context = {
            "source": "example-source", "accepted_commit": self.baseline,
            "current_upstream_commit": current,
            "source_identity": MODULE.source_identity_payload(skills[0].sources[0]),
            "tracking": "stable_tags", "current_release_tag": "v1.1.0",
        }
        MODULE.validate_review_source_contexts_current(skills[0], mirrors, context)
        run_git(self.mirror, "tag", "v1.2.0")
        self.assertEqual(report()["status"], "review_required")
        with self.assertRaisesRegex(ValueError, "release identity changed"):
            MODULE.validate_review_source_contexts_current(skills[0], mirrors, context)
        history = MODULE.read_state(state_path)["history"]
        self.assertEqual(len(history), 2)
        self.assertIsNone(history[0]["release_tag"])
        self.assertEqual(history[1]["release_tag"], "v1.1.0")

    def test_localized_non_git_provenance_keeps_identity_without_git_source(self) -> None:
        text = self.registry.read_text(encoding="utf-8").replace('name = "beta"\nstatus = "none"', 'name = "beta"\nstatus = "localized"')
        self.registry.write_text(text, encoding="utf-8")
        skills, mirrors = self.load()
        result = MODULE.validate_registry(skills, mirrors, self.skills)
        self.assertEqual(result["status"], "ok", result)
        beta = next(item for item in skills if item.name == "beta")
        rendered = MODULE.render_skill_reference(beta)
        self.assertIn("`localized`", rendered)
        self.assertIn("非 Git 官方包", rendered)
        self.assertNotIn("当前没有经用户确认", rendered)
        self.assertEqual(result["source_count"], 1)

    def test_localized_requires_notes_and_cannot_bypass_git_validation(self) -> None:
        from dataclasses import replace
        skills, mirrors = self.load()
        beta = next(item for item in skills if item.name == "beta")
        alpha = next(item for item in skills if item.name == "alpha")
        for changed in (replace(beta, status="localized", notes=""), replace(alpha, status="localized")):
            values = [changed if item.name == changed.name else item for item in skills]
            result = MODULE.validate_registry(values, mirrors, self.skills)
            self.assertEqual(result["status"], "invalid")
            self.assertTrue(any("localized status requires" in value for value in result["errors"]))

    def test_entry_relocation_with_content_changes_preserves_accepted_baseline(self) -> None:
        entry = self.mirror / "skills/source-skill/SKILL.md"
        entry.rename(self.mirror / "skills/source-skill/NEW-SKILL.md")
        (self.mirror / "skills/source-skill/NEW-SKILL.md").write_text("# Changed scientific review\n", encoding="utf-8")
        current = commit_all(self.mirror, "move and change entry")
        text = self.registry.read_text(encoding="utf-8").replace(
            'upstream_path = "skills/source-skill"',
            'upstream_path = "skills/source-skill"\nskill_entry_path = "skills/source-skill/NEW-SKILL.md"\naccepted_skill_entry_path = "skills/source-skill/SKILL.md"')
        text = text.replace('tracked_paths = ["SKILL.md", "scripts", "references"]',
                            'tracked_paths = ["SKILL.md", "NEW-SKILL.md", "scripts", "references"]')
        self.registry.write_text(text, encoding="utf-8")
        skills, mirrors = self.load()
        source = skills[0].sources[0]
        validation = MODULE.validate_registry(skills, mirrors, self.skills)
        self.assertEqual(validation["status"], "ok", validation)
        self.assertEqual(source.accepted_commit, self.baseline)
        self.assertEqual(MODULE.source_skill_entry_path(source, accepted=True), "skills/source-skill/SKILL.md")
        self.assertEqual(MODULE.source_diff(self.mirror, source, current)["status"], "review_required")
        with self.assertRaisesRegex(ValueError, "Source identity changed"):
            from dataclasses import replace
            changed = replace(skills[0], sources=(replace(source, accepted_skill_entry_path="skills/source-skill/NEW-SKILL.md"),))
            MODULE.validate_review_source_contexts_current(changed, mirrors, {
                "source": source.id, "accepted_commit": source.accepted_commit,
                "current_upstream_commit": current,
                "source_identity": MODULE.source_identity_payload(source)})

    def test_accepted_entry_rejects_unsafe_path_and_preserves_legacy_identity(self) -> None:
        from dataclasses import replace
        skills, mirrors = self.load()
        source = skills[0].sources[0]
        self.assertNotIn("accepted_skill_entry_path", MODULE.source_identity_payload(source))
        changed = replace(skills[0], sources=(replace(source, accepted_skill_entry_path="../SKILL.md"),))
        result = MODULE.validate_registry([changed, skills[1]], mirrors, self.skills)
        self.assertEqual(result["status"], "invalid")
        self.assertTrue(any("accepted_skill_entry_path" in error for error in result["errors"]))

    def test_complete_acceptance_removes_old_entry_override(self) -> None:
        text = self.registry.read_text(encoding="utf-8").replace(
            'upstream_path = "skills/source-skill"',
            'upstream_path = "skills/source-skill"\naccepted_skill_entry_path = "skills/source-skill/SKILL.md"')
        self.registry.write_text(text, encoding="utf-8")
        skills, mirrors = self.load()
        (self.mirror / "skills/source-skill/SKILL.md").write_text("# v2\n", encoding="utf-8")
        current = commit_all(self.mirror, "new entry content")
        workspace = self.finalize_and_apply_candidate(skills, mirrors, current)
        result = MODULE.complete_review(skills, mirrors, self.registry, self.skills, workspace,
                                        "alpha", "example-source", "2026-07-25", True)
        self.assertEqual(result["status"], "completed")
        self.assertNotIn("accepted_skill_entry_path =", self.registry.read_text(encoding="utf-8"))

    def test_check_review_and_acceptance_are_separate_and_legacy_state_survives(self) -> None:
        skills, mirrors = self.load()
        reports = self.root / "reports"
        state_path = reports / "state.json"
        MODULE.write_json(state_path, {
            "schema_version": 1, "custom_legacy": {"keep": True},
            "sources": {"example-source": {"last_seen_at": "old-observation"}},
            "history": [{"old_decision": "keep"}],
        })
        local = MODULE.build_report(skills, mirrors, reports, "2026-07-23", state_path,
                                    skills_root=self.skills)
        self.assertIsNone(local["sources"][0]["last_successful_check_at"])
        successful = MODULE.build_report(
            skills, mirrors, reports, "2026-07-24", state_path,
            mirror_results={"example": {"status": "already_up_to_date"}},
            skills_root=self.skills,
        )
        row = successful["sources"][0]
        self.assertEqual(row["accepted_commit"], self.baseline)
        self.assertEqual(row["last_successful_check_commit"], self.baseline)
        self.assertTrue(row["last_successful_check_at"])
        self.assertIsNone(row["last_reviewed_commit"])
        MODULE.record_review(state_path, "example-source", self.baseline, self.baseline, "rejected", True)
        failed = MODULE.build_report(
            skills, mirrors, reports, "2026-07-25", state_path,
            mirror_results={"example": {"status": "fetch_failed", "local_head": self.baseline,
                                         "error": "offline fixture"}},
            skills_root=self.skills,
        )
        blocked = failed["sources"][0]
        self.assertEqual(blocked["last_successful_check_at"], row["last_successful_check_at"])
        self.assertEqual(blocked["last_disposition"], "rejected")
        self.assertEqual(blocked["last_reviewed_commit"], self.baseline)
        self.assertEqual(blocked["accepted_commit"], self.baseline)
        state = MODULE.read_state(state_path)
        self.assertEqual(state["custom_legacy"], {"keep": True})
        self.assertEqual(state["history"][0], {"old_decision": "keep"})
        self.assertIn("最近成功检查", (reports / "2026-07-25" / "summary.md").read_text(encoding="utf-8"))

    def test_legacy_local_report_keeps_remote_attempt_unknown(self) -> None:
        skills, mirrors = self.load()
        reports = self.root / "reports"
        state_path = reports / "state.json"
        MODULE.write_json(state_path, {"sources": {"example-source": {
            "last_check_attempt_at": "2026-07-24T00:00:00+00:00", "last_check_status": "up_to_date"
        }}, "history": [{"keep": True}]})
        result = MODULE.build_report(skills, mirrors, reports, "2026-07-24", state_path)
        row = result["sources"][0]
        self.assertIsNone(row["last_remote_check_attempt_at"])
        self.assertIsNone(row["last_remote_check_status"])
        self.assertEqual(MODULE.read_state(state_path)["history"], [{"keep": True}])

    def test_same_day_success_then_review_and_report_preserve_remote_success(self) -> None:
        skills, mirrors = self.load()
        reports = self.root / "reports"
        state_path = reports / "state.json"
        successful_time = MODULE.datetime.fromisoformat("2026-07-24T01:00:00+00:00")
        local_time = MODULE.datetime.fromisoformat("2026-07-24T02:00:00+00:00")
        with patch.object(MODULE, "datetime", wraps=MODULE.datetime) as clock:
            clock.now.return_value = successful_time
            first = MODULE.build_report(skills, mirrors, reports, "2026-07-24", state_path,
                                        mirror_results={"example": {"status": "already_up_to_date"}})
        MODULE.record_review(state_path, "example-source", self.baseline, self.baseline, "no-impact", True)
        with patch.object(MODULE, "datetime", wraps=MODULE.datetime) as clock:
            clock.now.return_value = local_time
            result = MODULE.build_report(skills, mirrors, reports, "2026-07-24", state_path)
        row = result["sources"][0]
        self.assertEqual(row["last_remote_check_attempt_at"], successful_time.isoformat())
        self.assertEqual(row["last_remote_check_status"], "up_to_date")
        self.assertEqual(row["last_successful_check_at"], first["sources"][0]["last_successful_check_at"])
        self.assertEqual(row["last_check_attempt_at"], local_time.isoformat())
        self.assertNotEqual(row["last_remote_check_attempt_at"], result["generated_at"])

    def test_same_day_failure_is_not_erased_by_later_local_report(self) -> None:
        skills, mirrors = self.load()
        reports = self.root / "reports"
        state_path = reports / "state.json"
        times = [MODULE.datetime.fromisoformat(f"2026-07-24T0{hour}:00:00+00:00") for hour in (1, 2, 3)]
        receipts = [{"example": {"status": "already_up_to_date"}},
                    {"example": {"status": "fetch_failed", "local_head": self.baseline, "error": "offline fixture"}},
                    None]
        rows = []
        for checked_at, receipt in zip(times, receipts):
            with patch.object(MODULE, "datetime", wraps=MODULE.datetime) as clock:
                clock.now.return_value = checked_at
                result = MODULE.build_report(skills, mirrors, reports, "2026-07-24", state_path,
                                             mirror_results=receipt)
                rows.append(result["sources"][0])
        latest = rows[-1]
        self.assertEqual(latest["status"], "up_to_date")
        self.assertEqual(latest["last_remote_check_status"], "mirror_blocked")
        self.assertEqual(latest["last_remote_check_attempt_at"], times[1].isoformat())
        self.assertEqual(latest["last_successful_check_at"], times[0].isoformat())
        self.assertEqual(latest["last_local_check_at"], times[2].isoformat())
        stored = MODULE.read_state(state_path)["sources"]["example-source"]
        self.assertEqual(stored["last_remote_check_status"], "mirror_blocked")
        self.assertEqual(stored["last_check_status"], "up_to_date")

    def test_latest_review_orders_acceptance_and_preserves_unknown_legacy_dates(self) -> None:
        skills, _ = self.load()
        original_source = skills[0].sources[0]
        accepted_source = MODULE.replace(original_source, accepted_at="2026-08-01T12:00:00+00:00")
        older = {"last_reviewed_commit": "1" * 40, "last_reviewed_at": "2026-08-01T19:00:00+08:00",
                 "last_disposition": "rejected", "reviewed_against_accepted_commit": self.baseline}
        latest = MODULE.latest_review_metadata(accepted_source, older)
        self.assertEqual(latest["last_disposition"], "accepted")
        self.assertEqual(latest["last_reviewed_commit"], self.baseline)
        self.assertEqual(older["last_disposition"], "rejected")
        newer = {**older, "last_reviewed_at": "2026-08-02T00:00:00+00:00", "last_disposition": "no-impact"}
        self.assertEqual(MODULE.latest_review_metadata(accepted_source, newer)["last_disposition"], "no-impact")
        unknown = {"last_reviewed_commit": "2" * 40, "last_disposition": "rejected"}
        uncertain = MODULE.latest_review_metadata(accepted_source, unknown)
        self.assertTrue(uncertain["review_order_uncertain"])
        self.assertEqual(uncertain["last_reviewed_commit"], "2" * 40)
        self.assertIsNone(MODULE.latest_review_metadata(original_source, {})["last_reviewed_at"])
        self.assertEqual(MODULE.latest_review_metadata(accepted_source, {})["last_disposition"], "accepted")
        self.assertIsNone(MODULE.review_timestamp("2026-08-01"))
        self.assertIsNone(MODULE.review_timestamp("invalid"))

    def test_failed_diff_after_refresh_does_not_advance_success(self) -> None:
        (self.mirror / "skills/source-skill/SKILL.md").write_text("# changed\n", encoding="utf-8")
        commit_all(self.mirror, "new behavior")
        skills, mirrors = self.load()
        reports = self.root / "reports"
        with patch.object(MODULE, "source_diff", return_value={"status": "diff_failed", "changed": [], "error": "fixture"}):
            result = MODULE.build_report(
                skills, mirrors, reports, "2026-07-24", reports / "state.json",
                mirror_results={"example": {"status": "synced"}},
            )
        self.assertIsNone(result["sources"][0]["last_successful_check_at"])

    def test_private_root_reports_none_and_adopted_without_touching_public_files(self) -> None:
        private = self.root / "private-skills"
        write_skill(private, "alpha")
        write_skill(private, "beta")
        before = MODULE.tree_hash(self.skills)
        skills, mirrors = self.load()
        reports = self.root / "reports/private"
        result = MODULE.build_report(skills, mirrors, reports, "2026-07-24", reports / "state.json",
                                     skills_root=private, source_scope="private")
        self.assertEqual(result["check_error_count"], 0)
        self.assertEqual(result["source_count"], 1)
        locals_by_key = {item["skill_key"]: item for item in result["local_skills"]}
        self.assertEqual(locals_by_key["private:beta"]["status"], "none")
        self.assertEqual(locals_by_key["private:beta"]["adopted"], [])
        alpha = locals_by_key["private:alpha"]
        self.assertEqual(alpha["adopted"][0]["adopted"], ["workflow"])
        self.assertIsNone(alpha["adopted"][0]["accepted_local_digest"])
        self.assertEqual(result["sources"][0]["local_digest"], alpha["local_digest"])
        self.assertEqual(MODULE.tree_hash(self.skills), before)

    def test_local_digest_ignores_generated_sources_and_caches_but_detects_deletion(self) -> None:
        skill = self.skills / "alpha"
        before = MODULE.local_skill_digest(skill)
        (skill / "references").mkdir()
        (skill / "references/upstream-sources.md").write_text("generated source dates", encoding="utf-8")
        (skill / "__pycache__").mkdir()
        (skill / "__pycache__/script.pyc").write_bytes(b"cache")
        self.assertEqual(MODULE.local_skill_digest(skill), before)
        (skill / "references/guide.md").write_text("a real adopted behavior", encoding="utf-8")
        changed = MODULE.local_skill_digest(skill)
        self.assertNotEqual(changed, before)
        (skill / "references/guide.md").unlink()
        self.assertEqual(MODULE.local_skill_digest(skill), before)

    def add_second_source(self, skills, mirrors):
        second_mirror = self.root / "second-mirror"
        second_git_dir = self.external_git_root / "second.git"
        init_repo(second_mirror, second_git_dir)
        second_repo_url = "https://github.com/example/second-upstream.git"
        run_git(second_mirror, "remote", "add", "origin", second_repo_url)
        upstream = second_mirror / "skills" / "source-skill"
        (upstream / "scripts").mkdir(parents=True)
        (upstream / "references").mkdir()
        (upstream / "SKILL.md").write_text("# second source\n", encoding="utf-8")
        (upstream / "scripts" / "run.py").write_text("print('second v1')\n", encoding="utf-8")
        (upstream / "references" / "guide.md").write_text("second v1\n", encoding="utf-8")
        (second_mirror / "LICENSE").write_text("MIT\n", encoding="utf-8")
        second_baseline = commit_all(second_mirror, "initial second upstream")

        primary = skills[0].sources[0]
        secondary = MODULE.SourceRecord(
            **{
                **primary.__dict__,
                "id": "second-source",
                "mirror_id": "second",
                "repo_url": second_repo_url,
                "accepted_commit": second_baseline,
            }
        )
        combined_skill = MODULE.SkillRecord(
            **{**skills[0].__dict__, "sources": (primary, secondary)}
        )
        combined_skills = [combined_skill, *skills[1:]]
        combined_mirrors = dict(mirrors)
        combined_mirrors["second"] = MODULE.MirrorRecord(
            id="second",
            repo_url=second_repo_url,
            branch="main",
            local_path=second_mirror,
            exposure_policy="zero",
            git_dir_path=second_git_dir,
        )
        return combined_skills, combined_mirrors, second_mirror, secondary

    def run_cli(self, *args: str) -> tuple[int, dict]:
        output = io.StringIO()
        with patch.object(sys, "argv", [str(SCRIPT), *args]), contextlib.redirect_stdout(output):
            exit_code = MODULE.main()
        return exit_code, json.loads(output.getvalue())

    def finalize_and_apply_candidate(
        self,
        skills,
        mirrors,
        primary_head: str,
        additional_sources: list[tuple[str, str]] | None = None,
    ) -> Path:
        prepared = MODULE.prepare_review(
            skills,
            mirrors,
            self.skills,
            self.root / "reports",
            "2026-07-25",
            "alpha",
            "example-source",
            primary_head,
            additional_sources=additional_sources,
        )
        self.assertEqual(prepared["status"], "prepared")
        workspace = Path(prepared["workspace"])
        (workspace / "candidate_skill" / "SKILL.md").write_text(
            "---\nname: alpha\ndescription: completed candidate\n---\n\n# alpha completed\n",
            encoding="utf-8",
        )
        (workspace / "benefit-assessment.md").write_text(
            "# 收益评估\n\n状态：有可证明收益\n",
            encoding="utf-8",
        )
        (workspace / "test-report.md").write_text(
            "# 测试报告\n\n状态：通过\n",
            encoding="utf-8",
        )
        finalized = MODULE.finalize_review(
            skills,
            mirrors,
            self.skills,
            workspace,
            "alpha",
            "example-source",
            {
                "benefit_confirmed": True,
                "tests_passed": True,
                "license_ok": True,
                "risk_reviewed": True,
            },
        )
        self.assertEqual(finalized["status"], "awaiting_approval")
        applied = MODULE.apply_review(
            skills,
            mirrors,
            self.skills,
            workspace,
            "alpha",
            "example-source",
            True,
            "User explicitly approved alpha in this task.",
        )
        self.assertEqual(applied["status"], "applied_pending_retest")
        return workspace

    def add_second_source_to_registry(self, source) -> None:
        source_block = "\n".join(
            [
                "[[skill.source]]",
                f'id = "{source.id}"',
                f'mirror_id = "{source.mirror_id}"',
                f'repo_url = "{source.repo_url}"',
                f'upstream_path = "{source.upstream_path}"',
                f'accepted_commit = "{source.accepted_commit}"',
                f'license = "{source.license}"',
                f'baseline_kind = "{source.baseline_kind}"',
                'tracked_paths = ["SKILL.md", "scripts", "references"]',
                'license_paths = ["LICENSE"]',
                'evidence = ["fixture"]',
                'evidence_files = ["alpha/SKILL.md"]',
                'adopted = ["workflow"]',
                'excluded = ["telemetry"]',
                "",
            ]
        )
        text = self.registry.read_text(encoding="utf-8")
        marker = '[[skill]]\nname = "beta"'
        self.assertIn(marker, text)
        self.registry.write_text(text.replace(marker, f"{source_block}\n{marker}"), encoding="utf-8")

    def test_validate_requires_complete_skill_coverage(self) -> None:
        write_registry(self.registry, self.baseline, include_beta=False)
        skills, mirrors = self.load()
        result = MODULE.validate_registry(skills, mirrors, self.skills)
        self.assertEqual(result["status"], "incomplete_coverage")
        self.assertEqual(result["errors"], [])
        self.assertEqual(result["missing_skills"], ["beta"])
        self.assertIn("Skills missing from registry: beta", result["coverage_gaps"])

    def test_targeted_validate_and_render_ignore_unrelated_coverage_gap(self) -> None:
        write_registry(self.registry, self.baseline, include_beta=False)
        skills, mirrors = self.load()

        global_validation = MODULE.validate_registry(skills, mirrors, self.skills)
        self.assertEqual(global_validation["status"], "incomplete_coverage")
        targeted = MODULE.validate_registry(
            skills,
            mirrors,
            self.skills,
            skill_name="alpha",
        )
        self.assertEqual(targeted["status"], "ok", targeted)
        validate_exit, validate_payload = self.run_cli(
            "validate",
            "--registry",
            str(self.registry),
            "--mirrors-registry",
            str(self.mirrors),
            "--skills-root",
            str(self.skills),
            "--skill",
            "alpha",
            "--json",
        )
        self.assertEqual(validate_exit, 0)
        self.assertEqual(validate_payload["status"], "ok")
        rendered = MODULE.render_references(
            skills,
            self.skills,
            check_only=False,
            skill_name="alpha",
        )
        self.assertEqual(rendered["changed_skills"], ["alpha"])
        self.assertTrue((self.skills / "alpha" / "references" / "upstream-sources.md").is_file())
        self.assertFalse((self.skills / "beta" / "references" / "upstream-sources.md").exists())
        render_exit, render_payload = self.run_cli(
            "render",
            "--registry",
            str(self.registry),
            "--mirrors-registry",
            str(self.mirrors),
            "--skills-root",
            str(self.skills),
            "--skill",
            "alpha",
            "--check",
            "--json",
        )
        self.assertEqual(render_exit, 0)
        self.assertEqual(render_payload["status"], "up_to_date")

        (self.skills / "alpha" / "SKILL.md").write_text(
            "---\nname: wrong-name\ndescription: test\n---\n",
            encoding="utf-8",
        )
        invalid_target = MODULE.validate_registry(
            skills,
            mirrors,
            self.skills,
            skill_name="alpha",
        )
        self.assertEqual(invalid_target["status"], "invalid")
        self.assertTrue(any("directory/frontmatter mismatch" in item for item in invalid_target["errors"]))

    def test_weekly_run_keeps_full_outputs_when_registry_coverage_is_incomplete(self) -> None:
        write_registry(self.registry, self.baseline, include_beta=False)
        reports = self.root / "reports"
        refresh_payload = {
            "status": "ok",
            "exit_code": 0,
            "mirrors": [
                {
                    "id": "example",
                    "status": "already_up_to_date",
                    "local_head": self.baseline,
                }
            ],
        }
        with patch.object(MODULE, "refresh_mirrors", return_value=refresh_payload):
            exit_code, payload = self.run_cli(
                "weekly-run",
                "--registry",
                str(self.registry),
                "--mirrors-registry",
                str(self.mirrors),
                "--skills-root",
                str(self.skills),
                "--reports-root",
                str(reports),
                "--date",
                "2026-07-25",
                "--json",
            )

        self.assertEqual(exit_code, 2)
        self.assertEqual(payload["registry_coverage_gap_count"], 1)
        self.assertEqual(payload["sources"][0]["status"], "up_to_date")
        run_root = reports / "2026-07-25"
        preflight = json.loads((run_root / "preflight-validation.json").read_text(encoding="utf-8"))
        self.assertEqual(preflight["status"], "incomplete_coverage")
        self.assertTrue((run_root / "mirror-results.json").is_file())
        self.assertTrue((run_root / "summary.json").is_file())
        summary_markdown = (run_root / "summary.md").read_text(encoding="utf-8")
        self.assertIn("技能来源登记覆盖缺口", summary_markdown)
        self.assertIn("继续刷新镜像并生成完整", summary_markdown)

    def test_source_validation_failure_keeps_healthy_review_and_success_baseline(self) -> None:
        skills, mirrors = self.load()
        skills, mirrors, second_mirror, secondary = self.add_second_source(skills, mirrors)
        reports = self.root / "reports"
        state_path = reports / "state.json"
        previous = {"schema_version": 1, "sources": {"example-source": {
            "last_successful_check_at": "2026-07-01T00:00:00+00:00",
            "last_successful_check_commit": self.baseline}}, "history": []}
        MODULE.write_json(state_path, previous)
        validation = {"source_errors": {"example-source": ["alpha/example-source: skill entry missing"]}}
        payload = MODULE.build_report(skills, mirrors, reports, "2026-07-25", state_path,
                                      preflight_validation=validation, skills_root=self.skills)
        statuses = {row["source"]: row["status"] for row in payload["sources"]}
        self.assertEqual(statuses["example-source"], "source_validation_failed")
        self.assertEqual(statuses[secondary.id], "up_to_date")
        self.assertTrue(payload["report_fresh"])
        self.assertFalse(payload["report_complete"])
        state = MODULE.read_state(state_path)
        self.assertEqual(state["sources"]["example-source"]["last_successful_check_at"],
                         "2026-07-01T00:00:00+00:00")
        self.assertEqual(payload["sources"][0]["accepted_commit"], self.baseline)

    def test_source_io_error_does_not_stop_healthy_source_or_advance_success(self) -> None:
        skills, mirrors = self.load()
        skills, mirrors, second_mirror, secondary = self.add_second_source(skills, mirrors)
        reports = self.root / "reports"
        state_path = reports / "state.json"
        original = MODULE.inspect_mirror
        def inspect(mirror):
            if mirror.id == skills[0].sources[0].mirror_id:
                raise OSError("isolated source unavailable")
            return original(mirror)
        with patch.object(MODULE, "inspect_mirror", side_effect=inspect):
            payload = MODULE.build_report(skills, mirrors, reports, "2026-07-25", state_path,
                                          skills_root=self.skills)
        statuses = {row["source"]: row["status"] for row in payload["sources"]}
        self.assertEqual(statuses["example-source"], "source_check_failed")
        self.assertEqual(statuses[secondary.id], "up_to_date")
        self.assertFalse(payload["report_complete"])
        self.assertNotIn("last_successful_check_at", MODULE.read_state(state_path)["sources"]["example-source"])
        original_git = MODULE.git
        def source_git(mirror, args, **kwargs):
            if mirror == self.mirror:
                raise OSError("source filesystem failure")
            return original_git(mirror, args, **kwargs)
        with patch.object(MODULE, "git", side_effect=source_git):
            validation = MODULE.validate_registry(skills, mirrors, self.skills)
        self.assertIn("example-source", validation["source_errors"])
        self.assertEqual(validation["fatal_errors"], [])

    def test_missing_entry_is_source_error_but_unsafe_registry_is_fatal(self) -> None:
        from dataclasses import replace
        (self.mirror / "skills/source-skill/SKILL.md").unlink()
        commit_all(self.mirror, "remove entry")
        skills, mirrors = self.load()
        validation = MODULE.validate_registry(skills, mirrors, self.skills)
        self.assertIn("example-source", validation["source_errors"])
        self.assertEqual(validation["fatal_errors"], [])
        invalid = replace(skills[0], sources=(replace(skills[0].sources[0], upstream_path="../escape"),))
        validation = MODULE.validate_registry([invalid, skills[1]], mirrors, self.skills)
        self.assertTrue(any("safe repository-relative" in error for error in validation["fatal_errors"]))
        reports = self.root / "reports"
        code, payload = self.run_cli("report", "--registry", str(self.registry),
            "--mirrors-registry", str(self.mirrors), "--skills-root", str(self.skills),
            "--reports-root", str(reports), "--date", "2026-07-25", "--json")
        self.assertEqual(code, 2)
        self.assertTrue(payload["report_fresh"])
        self.assertEqual(payload["sources"][0]["status"], "source_validation_failed")

    def test_invalid_registry_marks_retained_summary_stale_without_replacing_it(self) -> None:
        reports = self.root / "reports"
        summary = reports / "2026-07-25/summary.json"
        summary.parent.mkdir(parents=True)
        summary.write_bytes(b'{"old":true}')
        self.registry.write_text('skill = ["bad"]', encoding="utf-8")
        code, payload = self.run_cli("report", "--registry", str(self.registry),
            "--mirrors-registry", str(self.mirrors), "--skills-root", str(self.skills),
            "--reports-root", str(reports), "--date", "2026-07-25", "--json")
        self.assertEqual(code, 2)
        self.assertFalse(payload["report_fresh"])
        self.assertEqual(payload["summary_status"], "stale_previous_summary")
        self.assertEqual(summary.read_bytes(), b'{"old":true}')

    def test_weekly_run_structural_error_writes_preflight_and_blocks_refresh(self) -> None:
        text = self.registry.read_text(encoding="utf-8").replace(
            'name = "beta"\nstatus = "none"',
            'name = "beta"\nstatus = "confirmed"',
        )
        self.registry.write_text(text, encoding="utf-8")
        reports = self.root / "reports"
        with patch.object(MODULE, "refresh_mirrors", side_effect=AssertionError("must not refresh")):
            exit_code, payload = self.run_cli(
                "weekly-run",
                "--registry",
                str(self.registry),
                "--mirrors-registry",
                str(self.mirrors),
                "--skills-root",
                str(self.skills),
                "--reports-root",
                str(reports),
                "--date",
                "2026-07-25",
                "--json",
            )

        self.assertEqual(exit_code, 2)
        self.assertEqual(payload["status"], "invalid")
        self.assertTrue(any("confirmed status requires" in item for item in payload["errors"]))
        run_root = reports / "2026-07-25"
        self.assertTrue((run_root / "preflight-validation.json").is_file())
        self.assertFalse((run_root / "mirror-results.json").exists())
        self.assertFalse((run_root / "summary.json").exists())

    def test_weekly_run_malformed_registry_shape_still_writes_preflight(self) -> None:
        self.registry.write_text('schema_version = 1\nskill = ["bad"]\n', encoding="utf-8")
        reports = self.root / "reports"
        with patch.object(MODULE, "refresh_mirrors", side_effect=AssertionError("must not refresh")):
            exit_code, payload = self.run_cli(
                "weekly-run",
                "--registry",
                str(self.registry),
                "--mirrors-registry",
                str(self.mirrors),
                "--skills-root",
                str(self.skills),
                "--reports-root",
                str(reports),
                "--date",
                "2026-07-25",
                "--json",
            )
        self.assertEqual(exit_code, 2)
        self.assertEqual(payload["status"], "invalid")
        self.assertIn("skill[0] must be a table", payload["errors"][0])
        preflight = json.loads(
            (reports / "2026-07-25" / "preflight-validation.json").read_text(encoding="utf-8")
        )
        self.assertEqual(preflight, payload)

    def test_load_mirrors_reuses_zero_exposure_path_validation(self) -> None:
        unsafe = self.root / "unsafe-git-dir.git"
        original = self.mirrors.read_text(encoding="utf-8")
        self.mirrors.write_text(
            original.replace(self.mirror_git_dir.as_posix(), unsafe.as_posix()),
            encoding="utf-8",
        )

        with self.assertRaisesRegex(ValueError, "outside mirror worktree root"):
            MODULE.load_mirrors(self.mirrors)

    def test_validate_supports_repository_root_sources_and_rejects_path_escape(self) -> None:
        (self.mirror / "SKILL.md").write_text("# root source\n", encoding="utf-8")
        baseline = commit_all(self.mirror, "add root skill")
        write_registry(self.registry, baseline)
        registry_text = self.registry.read_text(encoding="utf-8").replace(
            'upstream_path = "skills/source-skill"', 'upstream_path = "."'
        ).replace(
            'tracked_paths = ["SKILL.md", "scripts", "references"]',
            'tracked_paths = ["SKILL.md"]',
        )
        self.registry.write_text(registry_text, encoding="utf-8")
        skills, mirrors = self.load()
        self.assertEqual(MODULE.validate_registry(skills, mirrors, self.skills)["status"], "ok")

        self.registry.write_text(
            registry_text.replace('tracked_paths = ["SKILL.md"]', 'tracked_paths = ["../LICENSE"]'),
            encoding="utf-8",
        )
        skills, mirrors = self.load()
        invalid = MODULE.validate_registry(skills, mirrors, self.skills)
        self.assertEqual(invalid["status"], "invalid")
        self.assertTrue(any("repository-relative" in item for item in invalid["errors"]))

    def test_repository_root_scope_can_use_explicit_skill_entry(self) -> None:
        registry_text = self.registry.read_text(encoding="utf-8").replace(
            'upstream_path = "skills/source-skill"',
            'upstream_path = "."\nskill_entry_path = "skills/source-skill/SKILL.md"',
        ).replace(
            'tracked_paths = ["SKILL.md", "scripts", "references"]',
            'tracked_paths = ["skills/source-skill", "README.md"]',
        )
        self.registry.write_text(registry_text, encoding="utf-8")
        skills, mirrors = self.load()
        validation = MODULE.validate_registry(skills, mirrors, self.skills)
        self.assertEqual(validation["status"], "ok", validation["errors"])

        entry = self.mirror / "skills" / "source-skill" / "SKILL.md"
        entry.write_text("# source v2\n", encoding="utf-8")
        current = commit_all(self.mirror, "update nested entry")
        diff = MODULE.source_diff(self.mirror, skills[0].sources[0], current)
        self.assertEqual(diff["status"], "review_required")
        self.assertIn(
            "skills/source-skill/SKILL.md",
            [item["path"] for item in diff["changed"]],
        )

    def test_provenance_only_source_skips_license_and_candidate_updates(self) -> None:
        registry_text = self.registry.read_text(encoding="utf-8").replace(
            'baseline_kind = "exact"',
            'baseline_kind = "exact"\nupdate_policy = "provenance_only"',
            1,
        )
        self.registry.write_text(registry_text, encoding="utf-8")
        skills, mirrors = self.load()

        (self.mirror / "LICENSE").write_text("changed terms\n", encoding="utf-8")
        (self.mirror / "skills" / "source-skill" / "SKILL.md").write_text(
            "# source v2\n", encoding="utf-8"
        )
        current = commit_all(self.mirror, "change provenance-only source")
        diff = MODULE.source_diff(self.mirror, skills[0].sources[0], current)
        self.assertEqual(diff["status"], "provenance_only")

        report = MODULE.build_report(
            skills, mirrors, self.root / "reports", "2026-07-29", self.root / "state.json"
        )
        self.assertEqual(report["sources"][0]["status"], "provenance_only")
        blocked = MODULE.prepare_review(
            skills,
            mirrors,
            self.skills,
            self.root / "reports",
            "2026-07-29",
            "alpha",
            "example-source",
            current,
        )
        self.assertEqual(blocked["status"], "blocked_provenance_only")

    def test_provenance_only_source_allows_entry_removed_after_accepted_commit(self) -> None:
        registry_text = self.registry.read_text(encoding="utf-8").replace(
            'baseline_kind = "exact"',
            'baseline_kind = "exact"\nupdate_policy = "provenance_only"',
            1,
        )
        self.registry.write_text(registry_text, encoding="utf-8")
        run_git(self.mirror, "rm", "-r", "skills/source-skill")
        current = commit_all(self.mirror, "remove provenance-only source")
        skills, mirrors = self.load()

        validation = MODULE.validate_registry(skills, mirrors, self.skills)
        self.assertEqual(validation["status"], "ok", validation["errors"])
        self.assertTrue(
            any("provenance-only upstream path" in item for item in validation["warnings"])
        )
        diff = MODULE.source_diff(self.mirror, skills[0].sources[0], current)
        self.assertEqual(diff["status"], "provenance_only")
        report = MODULE.build_report(
            skills, mirrors, self.root / "reports", "2026-07-29", self.root / "state.json"
        )
        self.assertEqual(report["sources"][0]["status"], "provenance_only")
        blocked = MODULE.prepare_review(
            skills,
            mirrors,
            self.skills,
            self.root / "reports",
            "2026-07-29",
            "alpha",
            "example-source",
            current,
        )
        self.assertEqual(blocked["status"], "blocked_provenance_only")

    def test_rejects_unsafe_skill_entry_and_unknown_update_policy(self) -> None:
        registry_text = self.registry.read_text(encoding="utf-8").replace(
            'upstream_path = "skills/source-skill"',
            'upstream_path = "skills/source-skill"\n'
            'skill_entry_path = "../SKILL.md"\n'
            'update_policy = "automatic"',
        )
        self.registry.write_text(registry_text, encoding="utf-8")
        skills, mirrors = self.load()
        invalid = MODULE.validate_registry(skills, mirrors, self.skills)
        self.assertEqual(invalid["status"], "invalid")
        self.assertTrue(any("skill_entry_path" in item for item in invalid["errors"]))
        self.assertTrue(any("unsupported update_policy" in item for item in invalid["errors"]))

    def test_render_is_deterministic_and_detects_drift(self) -> None:
        skills, _ = self.load()
        first = MODULE.render_references(skills, self.skills, check_only=False)
        self.assertEqual(set(first["changed_skills"]), {"alpha", "beta"})
        self.assertIn("example-source", (self.skills / "alpha" / "references" / "upstream-sources.md").read_text(encoding="utf-8"))
        self.assertIn("没有经用户确认", (self.skills / "beta" / "references" / "upstream-sources.md").read_text(encoding="utf-8"))
        second = MODULE.render_references(skills, self.skills, check_only=True)
        self.assertEqual(second["status"], "up_to_date")

    def test_report_classifies_relevant_and_ignored_changes(self) -> None:
        skills, mirrors = self.load()
        reports = self.root / "reports"
        (self.mirror / "README.md").write_text("v2\n", encoding="utf-8")
        commit_all(self.mirror, "readme only")
        ignored = MODULE.build_report(skills, mirrors, reports, "2026-07-22", reports / "state.json")
        self.assertEqual(ignored["sources"][0]["status"], "no_relevant_change")

        (self.mirror / "skills" / "source-skill" / "scripts" / "run.py").write_text("print('v2')\n", encoding="utf-8")
        new_head = commit_all(self.mirror, "functional update")
        relevant = MODULE.build_report(skills, mirrors, reports, "2026-07-29", reports / "state.json")
        self.assertEqual(relevant["sources"][0]["status"], "review_required")
        self.assertEqual(relevant["sources"][0]["current_commit"], new_head)

    def test_blocked_mirror_records_observed_commit_without_marking_it_reviewed(self) -> None:
        skills, mirrors = self.load()
        reports = self.root / "reports"
        report = MODULE.build_report(
            skills,
            mirrors,
            reports,
            "2026-07-22",
            reports / "state.json",
            mirror_results={
                "example": {
                    "status": "sync_failed",
                    "local_head": self.baseline,
                    "error": "Local mirror has uncommitted changes; refusing to sync.",
                }
            },
        )

        self.assertEqual(report["sources"][0]["status"], "mirror_blocked")
        self.assertEqual(report["unreferenced_mirror_failure_count"], 0)
        self.assertEqual(report["check_error_count"], 1)
        source_row = report["sources"][0]
        for field in (
            "problem",
            "impact",
            "repair_plan",
            "automatic_action",
            "approval_required",
        ):
            self.assertIn(field, source_row)
        self.assertIn("未提交修改", source_row["problem"])
        self.assertTrue(source_row["approval_required"])
        self.assertTrue(any("git -C" in step for step in source_row["repair_plan"]))
        markdown = (reports / "2026-07-22" / "summary.md").read_text(encoding="utf-8")
        self.assertIn("## 异常详情与修复计划", markdown)
        self.assertIn("问题：", markdown)
        self.assertIn("修复步骤：", markdown)
        state = json.loads((reports / "state.json").read_text(encoding="utf-8"))
        source_state = state["sources"]["example-source"]
        self.assertEqual(source_state["last_seen_commit"], self.baseline)
        self.assertNotIn("last_reviewed_commit", source_state)

    def test_unreferenced_mirror_failure_is_reported_with_diagnosis_and_exit_code(self) -> None:
        skills, mirrors = self.load()
        reports = self.root / "reports"
        unused_path = self.root / "unused-mirror"
        mirrors["unused"] = MODULE.MirrorRecord(
            id="unused",
            repo_url="https://github.com/example/unused.git",
            branch="main",
            local_path=unused_path,
            exposure_policy="zero",
        )

        report = MODULE.build_report(
            skills,
            mirrors,
            reports,
            "2026-07-22",
            reports / "state.json",
            mirror_results={
                "unused": {
                    "id": "unused",
                    "status": "sync_failed",
                    "local_path": unused_path.as_posix(),
                    "local_head": "c" * 40,
                    "error": "error: cannot open '.git/FETCH_HEAD': Permission denied",
                }
            },
            mirror_refresh_exit_code=2,
        )

        self.assertEqual(report["source_count"], 1)
        self.assertEqual(report["unreferenced_mirror_failure_count"], 1)
        self.assertEqual(report["check_error_count"], 1)
        self.assertEqual(report["mirror_refresh_exit_code"], 2)
        failure = report["unreferenced_mirror_failures"][0]
        self.assertEqual(failure["mirror"], "unused")
        self.assertIn("Permission denied", failure["problem"])
        self.assertIn("未被正式 skill source 引用", failure["impact"])
        self.assertTrue(any("zero-exposure" in step for step in failure["repair_plan"]))

        persisted = json.loads((reports / "2026-07-22" / "summary.json").read_text(encoding="utf-8"))
        self.assertEqual(persisted["mirror_refresh_exit_code"], 2)
        self.assertEqual(persisted["unreferenced_mirror_failure_count"], 1)
        markdown = (reports / "2026-07-22" / "summary.md").read_text(encoding="utf-8")
        self.assertIn("镜像 `unused`", markdown)
        self.assertIn("Permission denied", markdown)
        self.assertIn("镜像刷新退出码：2", markdown)
        self.assertIn("修复步骤：", markdown)

    def test_unreferenced_healthy_mirror_is_not_reported(self) -> None:
        skills, mirrors = self.load()
        reports = self.root / "reports"
        mirrors["unused"] = MODULE.MirrorRecord(
            id="unused",
            repo_url="https://github.com/example/unused.git",
            branch="main",
            local_path=self.root / "unused-mirror",
            exposure_policy="zero",
        )

        report = MODULE.build_report(
            skills,
            mirrors,
            reports,
            "2026-07-22",
            reports / "state.json",
            mirror_results={"unused": {"id": "unused", "status": "already_up_to_date"}},
            mirror_refresh_exit_code=0,
        )

        self.assertEqual(report["unreferenced_mirror_failure_count"], 0)
        self.assertEqual(report["unreferenced_mirror_failures"], [])
        self.assertEqual(report["check_error_count"], 0)
        self.assertEqual(report["mirror_refresh_exit_code"], 0)

    def test_top_level_mirror_manager_error_blocks_all_missing_results(self) -> None:
        skills, mirrors = self.load()
        reports = self.root / "reports"
        refresh_payload = {
            "status": "error",
            "error": "registry load failed before mirror processing",
            "exit_code": 1,
        }
        mirror_results, manager_error = MODULE.normalize_mirror_refresh_results(
            refresh_payload, mirrors
        )
        self.assertEqual(manager_error, refresh_payload["error"])
        self.assertEqual(mirror_results["example"]["status"], "mirror_manager_failed")
        self.assertEqual(mirror_results["example"]["local_head"], self.baseline)

        report = MODULE.build_report(
            skills,
            mirrors,
            reports,
            "2026-07-22",
            reports / "state.json",
            mirror_results=mirror_results,
            mirror_refresh_exit_code=1,
            mirror_manager_error=manager_error,
        )
        self.assertEqual(report["sources"][0]["status"], "mirror_blocked")
        self.assertEqual(report["mirror_manager_error"], refresh_payload["error"])
        self.assertGreater(report["check_error_count"], 0)
        markdown = (reports / "2026-07-22" / "summary.md").read_text(encoding="utf-8")
        self.assertIn("镜像管理器全局异常", markdown)
        self.assertIn(refresh_payload["error"], markdown)
        self.assertIn("不得把缺失结果解释为无更新", markdown)

    def test_build_report_blocks_all_manager_failures_but_counts_root_cause_once(self) -> None:
        skills, mirrors = self.load()
        skills, mirrors, _, _ = self.add_second_source(skills, mirrors)
        reports = self.root / "reports"
        manager_error = "registry load failed before mirror processing"

        report = MODULE.build_report(
            skills,
            mirrors,
            reports,
            "2026-07-22",
            reports / "state.json",
            mirror_results={},
            mirror_refresh_exit_code=1,
            mirror_manager_error=manager_error,
        )

        self.assertEqual(report["source_count"], 2)
        self.assertTrue(all(row["status"] == "mirror_blocked" for row in report["sources"]))
        self.assertTrue(
            all(row["mirror_status"] == "mirror_manager_failed" for row in report["sources"])
        )
        self.assertEqual(report["check_error_count"], 1)

    def test_local_mirror_error_is_preserved_in_diagnosis(self) -> None:
        skills, mirrors = self.load()
        reports = self.root / "reports"
        local_error = "fatal: cannot read local Git metadata"

        report = MODULE.build_report(
            skills,
            mirrors,
            reports,
            "2026-07-22",
            reports / "state.json",
            mirror_results={
                "example": {
                    "id": "example",
                    "status": "sync_failed",
                    "local_head": self.baseline,
                    "local_error": local_error,
                }
            },
        )

        source_row = report["sources"][0]
        self.assertEqual(source_row["status"], "mirror_blocked")
        self.assertIn(local_error, source_row["problem"])
        markdown = (reports / "2026-07-22" / "summary.md").read_text(encoding="utf-8")
        self.assertIn(local_error, markdown)

    def test_inspect_mirror_verifies_actual_git_directory_and_blocks_missing_legacy(self) -> None:
        _, mirrors = self.load()
        mirror = mirrors["example"]

        healthy = MODULE.inspect_mirror(mirror)
        self.assertEqual(healthy["status"], "healthy")
        self.assertTrue(healthy["mirror_details"]["git_dir_matches_registry"])
        self.assertEqual(
            MODULE.canonical_path_key(Path(healthy["mirror_details"]["actual_git_dir_path"])),
            MODULE.canonical_path_key(mirror.git_dir_path),
        )

        mismatched = MODULE.MirrorRecord(
            **{**mirror.__dict__, "git_dir_path": self.root / "wrong-git-dir.git"}
        )
        mismatch = MODULE.inspect_mirror(mismatched)
        self.assertEqual(mismatch["status"], "git_dir_mismatch")
        self.assertFalse(mismatch["mirror_details"]["git_dir_matches_registry"])

        missing_legacy = MODULE.MirrorRecord(
            **{
                **mirror.__dict__,
                "local_path": self.root / "missing-legacy-worktree",
                "git_dir_path": None,
            }
        )
        blocked = MODULE.inspect_mirror(missing_legacy)
        self.assertEqual(blocked["status"], "blocked_missing_git_dir")
        diagnosis = MODULE.diagnose_report_row(
            {"status": blocked["status"], "changed": [], "current_commit": None},
            self.load()[0][0].sources[0],
            missing_legacy,
        )
        self.assertIn("git_dir_path", diagnosis["problem"])
        self.assertTrue(any("repo-mirrors.toml" in step for step in diagnosis["repair_plan"]))

        broken_path = self.root / "broken-mirror"
        broken_path.mkdir()
        broken = MODULE.MirrorRecord(
            **{
                **mirror.__dict__,
                "local_path": broken_path,
                "git_dir_path": self.external_git_root / "broken.git",
            }
        )
        broken_health = MODULE.inspect_mirror(broken)
        self.assertEqual(broken_health["status"], "mirror_error")
        broken_diagnosis = MODULE.diagnose_report_row(
            {
                "status": "mirror_error",
                "changed": [],
                "current_commit": None,
                "mirror_details": broken_health["mirror_details"],
            },
            self.load()[0][0].sources[0],
            broken,
        )
        self.assertIn("not a git repository", broken_diagnosis["problem"].lower())

    def test_diagnostics_cover_every_blocking_status(self) -> None:
        skills, mirrors = self.load()
        source = skills[0].sources[0]
        mirror = mirrors["example"]
        cases = {
            "mirror_blocked": {
                "mirror_status": "sync_failed",
                "error": "Git command timed out after 20 seconds.",
            },
            "blocked_missing_git_dir": {},
            "git_dir_mismatch": {
                "mirror_details": {
                    "expected_git_dir_path": "C:/expected.git",
                    "actual_git_dir_path": "D:/mirror/.git",
                    "git_dir_matches_registry": False,
                }
            },
            "tracked_diff_failed": {"error": "Tracked path diff timed out"},
            "dirty_mirror": {
                "mirror_details": {"actual_branch": "main", "actual_origin": mirror.repo_url},
            },
            "branch_mismatch": {
                "mirror_details": {"actual_branch": "develop", "actual_origin": mirror.repo_url},
            },
            "origin_mismatch": {
                "mirror_details": {"actual_branch": "main", "actual_origin": "https://example.test/wrong.git"},
            },
            "baseline_unavailable": {},
            "non_fast_forward": {},
            "diff_failed": {"error": "fatal: bad object"},
            "upstream_removed_or_moved": {},
            "license_review_required": {"changed": [{"change": "LICENSE", "path": "LICENSE"}]},
        }
        for status, extra in cases.items():
            with self.subTest(status=status):
                row = {
                    "skill": "alpha",
                    "source": source.id,
                    "status": status,
                    "current_commit": "b" * 40,
                    "changed": [],
                    **extra,
                }
                diagnosis = MODULE.diagnose_report_row(row, source, mirror)
                self.assertEqual(
                    set(diagnosis),
                    {
                        "problem",
                        "impact",
                        "repair_plan",
                        "automatic_action",
                        "approval_required",
                        "approval_reason",
                    },
                )
                self.assertTrue(diagnosis["problem"])
                self.assertTrue(diagnosis["impact"])
                self.assertGreaterEqual(len(diagnosis["repair_plan"]), 3)
                self.assertIsInstance(diagnosis["approval_required"], bool)

        for status in ("mirror_missing", "mirror_error"):
            with self.subTest(status=status):
                diagnosis = MODULE.diagnose_report_row(
                    {"status": status, "changed": [], "current_commit": None},
                    source,
                    mirror,
                )
                self.assertTrue(diagnosis["problem"])
                self.assertIsInstance(diagnosis["repair_plan"], list)

        non_fast_forward = MODULE.diagnose_report_row(
            {
                "status": "mirror_blocked",
                "mirror_status": "sync_failed",
                "error": "Fetched branch is not a fast-forward of the local mirror.",
                "changed": [],
                "current_commit": self.baseline,
            },
            source,
            mirror,
        )
        self.assertNotIn("git pull", non_fast_forward["problem"])
        self.assertIn("快进安全检查", non_fast_forward["problem"])

    def test_network_timeout_diagnosis_names_target_without_assuming_vpn_failure(self) -> None:
        skills, mirrors = self.load()
        source = skills[0].sources[0]
        mirror = mirrors["example"]
        diagnosis = MODULE.diagnose_report_row(
            {
                "status": "mirror_blocked",
                "mirror_status": "sync_failed",
                "error": "TLS handshake timed out after 20 seconds.",
                "changed": [],
                "current_commit": self.baseline,
            },
            source,
            mirror,
        )

        self.assertIn(mirror.repo_url, diagnosis["problem"])
        repair_text = "\n".join(diagnosis["repair_plan"])
        self.assertIn("curl.exe -I", repair_text)
        self.assertIn("git ls-remote", repair_text)
        self.assertIn("不能据此判断 VPN 不可用", repair_text)

    def test_rejected_commit_is_not_repeated_after_unrelated_commit(self) -> None:
        skills, mirrors = self.load()
        reports = self.root / "reports"
        source_file = self.mirror / "skills" / "source-skill" / "SKILL.md"
        source_file.write_text("# rejected change\n", encoding="utf-8")
        rejected_commit = commit_all(self.mirror, "rejected upstream change")
        MODULE.record_review(
            reports / "state.json",
            "example-source",
            rejected_commit,
            self.baseline,
            "rejected",
            True,
        )
        (self.mirror / "README.md").write_text("unrelated\n", encoding="utf-8")
        commit_all(self.mirror, "unrelated follow-up")

        report = MODULE.build_report(
            skills, mirrors, reports, "2026-07-29", reports / "state.json"
        )
        self.assertEqual(report["sources"][0]["status"], "no_relevant_change")
        state = json.loads((reports / "state.json").read_text(encoding="utf-8"))
        self.assertEqual(state["sources"]["example-source"]["last_disposition"], "no-impact")
        self.assertEqual(state["history"][-1]["disposition"], "no-impact")
        self.assertTrue(state["history"][-1]["automatic"])

    def test_structured_version_only_is_ignored_but_dependency_change_is_relevant(self) -> None:
        manifest = self.mirror / "skills" / "source-skill" / "manifest.json"
        manifest.write_text('{"version":"1.0.0","dependencies":{"a":"1"}}\n', encoding="utf-8")
        baseline = commit_all(self.mirror, "add manifest")
        write_registry(self.registry, baseline)
        registry_text = self.registry.read_text(encoding="utf-8").replace(
            'tracked_paths = ["SKILL.md", "scripts", "references"]',
            'tracked_paths = ["SKILL.md", "scripts", "references", "manifest.json"]',
        )
        self.registry.write_text(registry_text, encoding="utf-8")
        skills, mirrors = self.load()
        reports = self.root / "reports"

        manifest.write_text('{"version":"1.0.1","dependencies":{"a":"1"}}\n', encoding="utf-8")
        commit_all(self.mirror, "version only")
        version_report = MODULE.build_report(
            skills, mirrors, reports, "2026-07-22", reports / "state.json"
        )
        self.assertEqual(version_report["sources"][0]["status"], "no_relevant_change")

        manifest.write_text('{"version":"1.0.2","dependencies":{"a":"2"}}\n', encoding="utf-8")
        commit_all(self.mirror, "dependency update")
        dependency_report = MODULE.build_report(
            skills, mirrors, reports, "2026-07-29", reports / "state.json"
        )
        self.assertEqual(dependency_report["sources"][0]["status"], "review_required")

    def test_new_behavior_path_can_be_tracked_after_accepted_baseline(self) -> None:
        sections = self.mirror / "skills" / "source-skill" / "sections"
        sections.mkdir()
        (sections / "release-body.md").write_text("new behavior\n", encoding="utf-8")
        current = commit_all(self.mirror, "extract behavior section")
        registry_text = self.registry.read_text(encoding="utf-8").replace(
            'tracked_paths = ["SKILL.md", "scripts", "references"]',
            'tracked_paths = ["SKILL.md", "scripts", "references", "sections"]',
        )
        self.registry.write_text(registry_text, encoding="utf-8")
        skills, mirrors = self.load()

        validation = MODULE.validate_registry(skills, mirrors, self.skills)
        self.assertEqual(validation["status"], "ok", validation["errors"])
        diff = MODULE.source_diff(self.mirror, skills[0].sources[0], current)
        self.assertEqual(diff["status"], "review_required")
        self.assertIn(
            "skills/source-skill/sections/release-body.md",
            [item["path"] for item in diff["changed"]],
        )

    def test_license_change_and_upstream_removal_are_blocked(self) -> None:
        skills, mirrors = self.load()
        (self.mirror / "LICENSE").write_text("changed terms\n", encoding="utf-8")
        license_head = commit_all(self.mirror, "license change")
        license_diff = MODULE.source_diff(self.mirror, skills[0].sources[0], license_head)
        self.assertEqual(license_diff["status"], "license_review_required")

        (self.mirror / "skills" / "source-skill" / "SKILL.md").write_text(
            "# change after rejected license\n", encoding="utf-8"
        )
        later_head = commit_all(self.mirror, "functional change after license")
        still_license_blocked = MODULE.source_diff(
            self.mirror, skills[0].sources[0], later_head, comparison_base=license_head
        )
        self.assertEqual(still_license_blocked["status"], "license_review_required")

        run_git(self.mirror, "rm", "-r", "skills/source-skill")
        removed_head = commit_all(self.mirror, "remove upstream skill")
        removed = MODULE.source_diff(self.mirror, skills[0].sources[0], removed_head)
        self.assertEqual(removed["status"], "upstream_removed_or_moved")
        invalid = MODULE.validate_registry(skills, mirrors, self.skills)
        self.assertEqual(invalid["status"], "invalid")
        self.assertTrue(any("skill entry missing at current HEAD" in item for item in invalid["errors"]))

    def declarative_license_source(self):
        upstream = self.mirror / "skills" / "source-skill" / "SKILL.md"
        upstream.write_text(
            "---\nname: source-skill\nlicense: MIT\nversion: 1.0\n---\n\n# Source\n\nBody v1.\n",
            encoding="utf-8",
        )
        (self.mirror / "README.md").write_text(
            "# Project\n\nIntro v1.\n\n> ## License\n>\n> MIT · Author\n\n> ## History\n",
            encoding="utf-8",
        )
        baseline = commit_all(self.mirror, "declarative license baseline")
        skills, mirrors = self.load()
        source = MODULE.SourceRecord(
            **{
                **skills[0].sources[0].__dict__,
                "accepted_commit": baseline,
                "license_paths": ("skills/source-skill/SKILL.md", "README.md"),
            }
        )
        return source, mirrors

    def test_unrelated_skill_and_readme_edits_do_not_change_license(self) -> None:
        source, _ = self.declarative_license_source()
        upstream = self.mirror / "skills" / "source-skill" / "SKILL.md"
        upstream.write_text(
            "---\nname: source-skill\nlicense: \"MIT\"\nversion: 1.1\n---\n\n# Source\n\nBody v2.\n",
            encoding="utf-8",
        )
        readme = self.mirror / "README.md"
        readme.write_text(readme.read_text(encoding="utf-8").replace("Intro v1.", "Intro v2."), encoding="utf-8")
        current = commit_all(self.mirror, "non-license documentation changes")

        diff = MODULE.source_diff(self.mirror, source, current)

        self.assertEqual(diff["status"], "review_required")
        self.assertNotEqual(diff["status"], "license_review_required")

    def test_frontmatter_license_change_or_removal_is_blocked(self) -> None:
        source, _ = self.declarative_license_source()
        upstream = self.mirror / "skills" / "source-skill" / "SKILL.md"
        upstream.write_text(
            upstream.read_text(encoding="utf-8").replace("license: MIT", "license: Apache-2.0"),
            encoding="utf-8",
        )
        changed_head = commit_all(self.mirror, "change frontmatter license")
        changed = MODULE.source_diff(self.mirror, source, changed_head)
        self.assertEqual(changed["status"], "license_review_required")

        upstream.write_text(
            upstream.read_text(encoding="utf-8").replace("license: Apache-2.0\n", ""),
            encoding="utf-8",
        )
        removed_head = commit_all(self.mirror, "remove frontmatter license")
        removed = MODULE.source_diff(self.mirror, source, removed_head)
        self.assertEqual(removed["status"], "license_review_required")

    def test_readme_license_section_change_or_removal_is_blocked(self) -> None:
        source, _ = self.declarative_license_source()
        readme = self.mirror / "README.md"
        readme.write_text(
            readme.read_text(encoding="utf-8").replace("MIT · Author", "Apache-2.0 · Author"),
            encoding="utf-8",
        )
        changed_head = commit_all(self.mirror, "change README license")
        changed = MODULE.source_diff(self.mirror, source, changed_head)
        self.assertEqual(changed["status"], "license_review_required")

        readme.write_text("# Project\n\nLicense section removed.\n", encoding="utf-8")
        removed_head = commit_all(self.mirror, "remove README license section")
        removed = MODULE.source_diff(self.mirror, source, removed_head)
        self.assertEqual(removed["status"], "license_review_required")

    def test_verified_path_migration_preserves_accepted_path_and_allows_review(self) -> None:
        run_git(
            self.mirror,
            "mv",
            "skills/source-skill",
            "skills/source-skill-renamed",
        )
        migration_commit = commit_all(self.mirror, "move source skill")
        registry_text = self.registry.read_text(encoding="utf-8").replace(
            'upstream_path = "skills/source-skill"',
            "\n".join(
                [
                    'upstream_path = "skills/source-skill-renamed"',
                    'accepted_upstream_path = "skills/source-skill"',
                    f'path_migration_commit = "{migration_commit}"',
                    'path_migration_evidence = ["Git R100 rename with identical trees."]',
                ]
            ),
        )
        self.registry.write_text(registry_text, encoding="utf-8")
        skills, mirrors = self.load()

        validation = MODULE.validate_registry(skills, mirrors, self.skills)
        self.assertEqual(validation["status"], "ok", validation["errors"])
        source = skills[0].sources[0]
        self.assertEqual(source.accepted_upstream_path, "skills/source-skill")
        self.assertEqual(source.upstream_path, "skills/source-skill-renamed")
        self.assertEqual(source.accepted_commit, self.baseline)

        diff = MODULE.source_diff(self.mirror, source, migration_commit)
        self.assertEqual(diff["status"], "review_required")
        renamed = [item for item in diff["changed"] if item["change"].startswith("R")]
        self.assertTrue(renamed)

        rendered = MODULE.render_skill_reference(skills[0])
        self.assertIn("接受时上游路径", rendered)
        self.assertIn(migration_commit, rendered)

    def test_validate_flags_license_path_missing_at_current_head_except_provenance_only(self) -> None:
        sub_license = self.mirror / "skills" / "LICENSE"
        sub_license.write_text("MIT License\n", encoding="utf-8")
        baseline = commit_all(self.mirror, "add pack license")

        (self.mirror / "packs" / "skills").mkdir(parents=True, exist_ok=True)
        run_git(self.mirror, "mv", "skills/source-skill", "packs/skills/source-skill")
        run_git(self.mirror, "mv", "skills/LICENSE", "packs/skills/LICENSE")
        migration_commit = commit_all(self.mirror, "move pack directory and pack license")

        registry_text = (
            self.registry.read_text(encoding="utf-8")
            .replace(f'accepted_commit = "{self.baseline}"', f'accepted_commit = "{baseline}"')
            .replace(
                'upstream_path = "skills/source-skill"',
                "\n".join(
                    [
                        'upstream_path = "packs/skills/source-skill"',
                        'accepted_upstream_path = "skills/source-skill"',
                        f'path_migration_commit = "{migration_commit}"',
                        'path_migration_evidence = ["Moved into packs/skills with identical skill tree."]',
                    ]
                ),
            )
            .replace('license_paths = ["LICENSE"]', 'license_paths = ["LICENSE", "skills/LICENSE"]')
        )
        self.registry.write_text(registry_text, encoding="utf-8")
        skills, mirrors = self.load()

        validation = MODULE.validate_registry(skills, mirrors, self.skills)
        self.assertEqual(validation["status"], "invalid")
        self.assertEqual(validation["fatal_errors"], [])
        self.assertTrue(
            any(
                "license path missing at current HEAD: skills/LICENSE" in item
                for item in validation["source_errors"].get("example-source", [])
            ),
            validation,
        )

        provenance_text = registry_text.replace(
            'baseline_kind = "exact"',
            'baseline_kind = "exact"\nupdate_policy = "provenance_only"',
        )
        self.registry.write_text(provenance_text, encoding="utf-8")
        prov_skills, prov_mirrors = self.load()
        prov_validation = MODULE.validate_registry(prov_skills, prov_mirrors, self.skills)
        self.assertEqual(prov_validation["status"], "ok", prov_validation["errors"])

    def test_prepare_review_does_not_touch_source_and_blocks_dirty_target(self) -> None:
        skills, mirrors = self.load()
        (self.mirror / "skills" / "source-skill" / "SKILL.md").write_text("# source v2\n", encoding="utf-8")
        commit_all(self.mirror, "upstream change")
        before = MODULE.tree_hash(self.skills / "alpha")
        prepared = MODULE.prepare_review(
            skills,
            mirrors,
            self.skills,
            self.root / "reports",
            "2026-07-22",
            "alpha",
            "example-source",
            run_git(self.mirror, "rev-parse", "HEAD"),
        )
        self.assertEqual(prepared["status"], "prepared")
        self.assertEqual(MODULE.tree_hash(self.skills / "alpha"), before)
        workspace = Path(prepared["workspace"])
        self.assertTrue((workspace / "old_skill" / "SKILL.md").is_file())
        self.assertTrue((workspace / "candidate_skill" / "SKILL.md").is_file())

        (self.skills / "alpha" / "SKILL.md").write_text("dirty\n", encoding="utf-8")
        blocked = MODULE.prepare_review(
            skills,
            mirrors,
            self.skills,
            self.root / "reports",
            "2026-07-29",
            "alpha",
            "example-source",
            run_git(self.mirror, "rev-parse", "HEAD"),
        )
        self.assertEqual(blocked["status"], "blocked_dirty_target")

    def test_record_review_requires_explicit_confirmation(self) -> None:
        state = self.root / "state.json"
        with self.assertRaises(ValueError):
            MODULE.record_review(state, "example-source", self.baseline, self.baseline, "rejected", False)
        result = MODULE.record_review(
            state, "example-source", self.baseline, self.baseline, "rejected", True
        )
        self.assertEqual(result["status"], "recorded")
        payload = json.loads(state.read_text(encoding="utf-8"))
        self.assertEqual(payload["sources"]["example-source"]["last_disposition"], "rejected")
        self.assertEqual(
            payload["sources"]["example-source"]["reviewed_against_accepted_commit"], self.baseline
        )
        with self.assertRaises(ValueError):
            MODULE.record_review(
                state, "example-source", self.baseline, self.baseline, "accepted", True
            )

    def test_finalize_and_apply_require_complete_current_approval(self) -> None:
        skills, mirrors = self.load()
        upstream = self.mirror / "skills" / "source-skill" / "SKILL.md"
        upstream.write_text("# source v2\n", encoding="utf-8")
        head = commit_all(self.mirror, "functional update")
        prepared = MODULE.prepare_review(
            skills,
            mirrors,
            self.skills,
            self.root / "reports",
            "2026-07-22",
            "alpha",
            "example-source",
            head,
        )
        workspace = Path(prepared["workspace"])
        candidate = workspace / "candidate_skill" / "SKILL.md"
        candidate.write_bytes(
            b"---\nname: alpha\ndescription: improved\n---\n\n# alpha improved\n"
        )
        expected_candidate_bytes = candidate.read_bytes()
        run_git(self.skills, "config", "core.autocrlf", "true")
        before = MODULE.tree_hash(self.skills / "alpha")
        incomplete = MODULE.finalize_review(
            skills,
            mirrors,
            self.skills,
            workspace,
            "alpha",
            "example-source",
            {"benefit_confirmed": True, "tests_passed": False, "license_ok": True, "risk_reviewed": True},
        )
        self.assertEqual(incomplete["status"], "blocked_review_incomplete")
        self.assertEqual(MODULE.tree_hash(self.skills / "alpha"), before)
        empty_gates = MODULE.finalize_review(
            skills,
            mirrors,
            self.skills,
            workspace,
            "alpha",
            "example-source",
            {},
        )
        self.assertEqual(empty_gates["status"], "blocked_review_incomplete")
        self.assertEqual(set(empty_gates["missing_gates"]), MODULE.REQUIRED_REVIEW_GATES)

        (workspace / "benefit-assessment.md").write_text(
            "# 收益评估\n\n状态：有可证明收益\n", encoding="utf-8"
        )
        (workspace / "test-report.md").write_text(
            "# 测试报告\n\n状态：通过\n", encoding="utf-8"
        )
        finalized = MODULE.finalize_review(
            skills,
            mirrors,
            self.skills,
            workspace,
            "alpha",
            "example-source",
            {"benefit_confirmed": True, "tests_passed": True, "license_ok": True, "risk_reviewed": True},
        )
        self.assertEqual(finalized["status"], "awaiting_approval")
        self.assertEqual(MODULE.tree_hash(self.skills / "alpha"), before)

        reports = self.root / "reports"
        weekly = MODULE.build_report(
            skills,
            mirrors,
            reports,
            "2026-07-29",
            reports / "state.json",
        )
        weekly_source = weekly["sources"][0]
        self.assertEqual(weekly_source["status"], "awaiting_approval")
        self.assertEqual(Path(weekly_source["review_workspace"]), workspace.resolve())
        weekly_markdown = (reports / "2026-07-29" / "summary.md").read_text(encoding="utf-8")
        self.assertIn("## 等待逐项批准", weekly_markdown)
        self.assertIn(str(workspace.resolve()), weekly_markdown)
        self.assertIn("隔离可选升级草稿，不是新安装的技能", weekly_markdown)
        self.assertIn("正式本地技能仍保持原样并可继续使用", weekly_markdown)
        self.assertIn("只衡量本次拟议行为", weekly_markdown)
        self.assertIn("不能证明旧技能整体失效或不可用", weekly_markdown)
        state = json.loads((reports / "state.json").read_text(encoding="utf-8"))
        source_state = state["sources"]["example-source"]
        self.assertEqual(source_state["last_seen_commit"], head)
        self.assertNotIn("last_reviewed_commit", source_state)
        self.assertEqual(skills[0].sources[0].accepted_commit, self.baseline)

        changed_source_identity = MODULE.SourceRecord(
            **{
                **skills[0].sources[0].__dict__,
                "tracked_paths": (*skills[0].sources[0].tracked_paths, "sections"),
            }
        )
        changed_skill_identity = MODULE.SkillRecord(
            **{**skills[0].__dict__, "sources": (changed_source_identity,)}
        )
        with self.assertRaisesRegex(ValueError, "Source identity changed"):
            MODULE.apply_review(
                [changed_skill_identity, *skills[1:]],
                mirrors,
                self.skills,
                workspace,
                "alpha",
                "example-source",
                True,
                "User approved this skill candidate in the active task.",
            )

        test_report = workspace / "test-report.md"
        original_test_report = test_report.read_text(encoding="utf-8")
        test_report.write_text(original_test_report + "tampered\n", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "Review evidence changed"):
            MODULE.apply_review(
                skills,
                mirrors,
                self.skills,
                workspace,
                "alpha",
                "example-source",
                True,
                "User approved this skill candidate in the active task.",
            )
        test_report.write_text(original_test_report, encoding="utf-8")
        context_path = workspace / "review-context.json"
        finalized_context = json.loads(context_path.read_text(encoding="utf-8"))
        empty_evidence_context = dict(finalized_context)
        empty_evidence_context["review_evidence_sha256"] = {}
        context_path.write_text(json.dumps(empty_evidence_context, indent=2), encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "Required review evidence hashes are missing"):
            MODULE.apply_review(
                skills,
                mirrors,
                self.skills,
                workspace,
                "alpha",
                "example-source",
                True,
                "User approved this skill candidate in the active task.",
            )
        context_path.write_text(json.dumps(finalized_context, indent=2), encoding="utf-8")
        with self.assertRaises(ValueError):
            MODULE.apply_review(
                skills, mirrors, self.skills, workspace, "alpha", "example-source", False, ""
            )

        applied = MODULE.apply_review(
            skills,
            mirrors,
            self.skills,
            workspace,
            "alpha",
            "example-source",
            True,
            "User approved this skill candidate in the active task.",
        )
        self.assertEqual(applied["status"], "applied_pending_retest")
        self.assertIn("alpha improved", (self.skills / "alpha" / "SKILL.md").read_text(encoding="utf-8"))
        self.assertEqual((self.skills / "alpha" / "SKILL.md").read_bytes(), expected_candidate_bytes)

    def test_complete_review_updates_single_source_and_is_idempotent(self) -> None:
        registry_text = self.registry.read_text(encoding="utf-8").replace(
            'upstream_path = "skills/source-skill"\naccepted_commit =',
            'upstream_path = "skills/source-skill"\n'
            'accepted_upstream_path = "skills/source-skill"\naccepted_commit =',
        )
        self.registry.write_text(registry_text, encoding="utf-8")
        skills, mirrors = self.load()
        upstream = self.mirror / "skills" / "source-skill" / "SKILL.md"
        upstream.write_text("# source v2\n", encoding="utf-8")
        head = commit_all(self.mirror, "functional update")
        workspace = self.finalize_and_apply_candidate(skills, mirrors, head)

        with self.assertRaisesRegex(ValueError, "confirm-retest-passed"):
            MODULE.complete_review(
                skills,
                mirrors,
                self.registry,
                self.skills,
                workspace,
                "alpha",
                "example-source",
                "2026-07-25",
                False,
            )

        unrelated_content = "user-owned unrelated change\n"
        (self.skills / "beta" / "SKILL.md").write_text(unrelated_content, encoding="utf-8")
        completed = MODULE.complete_review(
            skills,
            mirrors,
            self.registry,
            self.skills,
            workspace,
            "alpha",
            "example-source",
            "2026-07-25",
            True,
        )
        self.assertEqual(completed["status"], "completed")
        reloaded = MODULE.load_sources(self.registry)
        alpha = next(record for record in reloaded if record.name == "alpha")
        source = alpha.sources[0]
        self.assertEqual(alpha.last_review_date, "2026-07-25")
        self.assertEqual(source.accepted_commit, head)
        self.assertEqual(source.accepted_upstream_path, source.upstream_path)
        self.assertEqual(source.path_migration_commit, "")
        self.assertNotIn("accepted_upstream_path =", self.registry.read_text(encoding="utf-8"))
        rendered = (self.skills / "alpha" / "references" / "upstream-sources.md").read_text(
            encoding="utf-8"
        )
        self.assertIn(head, rendered)
        self.assertEqual((self.skills / "beta" / "SKILL.md").read_text(encoding="utf-8"), unrelated_content)
        context = json.loads((workspace / "review-context.json").read_text(encoding="utf-8"))
        self.assertEqual(context["candidate_status"], "completed")
        self.assertEqual(source.accepted_at, context["completed_at"])
        self.assertIsNotNone(MODULE.review_timestamp(source.accepted_at))
        self.assertIn(source.accepted_at, rendered)
        reports = self.root / "reports"
        old_review = {"last_reviewed_commit": self.baseline, "last_reviewed_at": "2020-01-01T00:00:00+00:00",
                      "last_disposition": "rejected", "reviewed_against_accepted_commit": self.baseline}
        MODULE.write_json(reports / "state.json", {"sources": {"example-source": old_review},
                                                  "history": [{"historical_decision": "keep"}]})
        report = MODULE.build_report(reloaded, mirrors, reports, "2026-07-25", reports / "state.json")
        row = report["sources"][0]
        self.assertEqual(row["last_disposition"], "accepted")
        self.assertEqual(row["last_reviewed_commit"], head)
        self.assertEqual(row["last_reviewed_at"], source.accepted_at)
        self.assertEqual(row["accepted_commit"], head)
        stored_state = MODULE.read_state(reports / "state.json")
        self.assertEqual(stored_state["sources"]["example-source"]["last_disposition"], "rejected")
        self.assertEqual(stored_state["history"], [{"historical_decision": "keep"}])

        repeated = MODULE.complete_review(
            reloaded,
            mirrors,
            self.registry,
            self.skills,
            workspace,
            "alpha",
            "example-source",
            "2026-07-25",
            True,
        )
        self.assertEqual(repeated["status"], "already_completed")

        registry_text = self.registry.read_text(encoding="utf-8").replace(
            'tracked_paths = ["SKILL.md", "scripts", "references"]',
            'tracked_paths = ["SKILL.md", "scripts", "references", "new-behavior"]',
            1,
        )
        self.registry.write_text(registry_text, encoding="utf-8")
        drifted = MODULE.load_sources(self.registry)
        with self.assertRaisesRegex(ValueError, "Completed source identity drifted"):
            MODULE.complete_review(
                drifted,
                mirrors,
                self.registry,
                self.skills,
                workspace,
                "alpha",
                "example-source",
                "2026-07-25",
                True,
            )

    def test_complete_review_removes_multiline_path_migration_evidence(self) -> None:
        run_git(self.mirror, "mv", "skills/source-skill", "skills/source-skill-renamed")
        migration_commit = commit_all(self.mirror, "move source skill")
        registry_text = self.registry.read_text(encoding="utf-8").replace(
            'upstream_path = "skills/source-skill"',
            "\n".join(
                [
                    'upstream_path = "skills/source-skill-renamed"',
                    'accepted_upstream_path = "skills/source-skill"',
                    f'path_migration_commit = "{migration_commit}"',
                    "path_migration_evidence = [",
                    '  "Git R100 rename.",',
                    '  "Pre- and post-migration trees are identical.",',
                    "]",
                ]
            ),
        )
        self.registry.write_text(registry_text, encoding="utf-8")
        skills, mirrors = self.load()
        workspace = self.finalize_and_apply_candidate(skills, mirrors, migration_commit)

        completed = MODULE.complete_review(
            skills,
            mirrors,
            self.registry,
            self.skills,
            workspace,
            "alpha",
            "example-source",
            "2026-07-25",
            True,
        )

        self.assertEqual(completed["status"], "completed")
        updated_text = self.registry.read_text(encoding="utf-8")
        self.assertNotIn("accepted_upstream_path =", updated_text)
        self.assertNotIn("path_migration_commit =", updated_text)
        self.assertNotIn("path_migration_evidence =", updated_text)
        source = MODULE.load_sources(self.registry)[0].sources[0]
        self.assertEqual(source.accepted_commit, migration_commit)
        self.assertEqual(source.accepted_upstream_path, "skills/source-skill-renamed")

    def test_complete_review_rolls_back_on_write_failure(self) -> None:
        skills, mirrors = self.load()
        upstream = self.mirror / "skills" / "source-skill" / "SKILL.md"
        upstream.write_text("# source v2\n", encoding="utf-8")
        head = commit_all(self.mirror, "functional update")
        workspace = self.finalize_and_apply_candidate(skills, mirrors, head)
        context_path = workspace / "review-context.json"
        reference_path = self.skills / "alpha" / "references" / "upstream-sources.md"
        originals = {
            self.registry: self.registry.read_bytes(),
            context_path: context_path.read_bytes(),
            reference_path: None,
        }
        original_atomic_write = MODULE.atomic_write_bytes
        failed_once = False

        def fail_reference_once(path: Path, payload: bytes) -> None:
            nonlocal failed_once
            if path == reference_path and not failed_once:
                failed_once = True
                raise OSError("injected reference write failure")
            original_atomic_write(path, payload)

        with patch.object(MODULE, "atomic_write_bytes", side_effect=fail_reference_once):
            with self.assertRaisesRegex(OSError, "injected reference write failure"):
                MODULE.complete_review(
                    skills,
                    mirrors,
                    self.registry,
                    self.skills,
                    workspace,
                    "alpha",
                    "example-source",
                    "2026-07-25",
                    True,
                )

        self.assertEqual(self.registry.read_bytes(), originals[self.registry])
        self.assertEqual(context_path.read_bytes(), originals[context_path])
        self.assertFalse(reference_path.exists())
        self.assertFalse(MODULE.completion_transaction_path(workspace).exists())

    def test_complete_review_recovers_interrupted_transaction_on_rerun(self) -> None:
        skills, mirrors = self.load()
        upstream = self.mirror / "skills" / "source-skill" / "SKILL.md"
        upstream.write_text("# source v2\n", encoding="utf-8")
        head = commit_all(self.mirror, "functional update")
        workspace = self.finalize_and_apply_candidate(skills, mirrors, head)
        reference_path = self.skills / "alpha" / "references" / "upstream-sources.md"
        original_registry = self.registry.read_bytes()
        original_atomic_write = MODULE.atomic_write_bytes
        interrupted = False

        def interrupt_reference_once(path: Path, payload: bytes) -> None:
            nonlocal interrupted
            if path == reference_path and not interrupted:
                interrupted = True
                raise KeyboardInterrupt("injected process interruption")
            original_atomic_write(path, payload)

        with patch.object(MODULE, "atomic_write_bytes", side_effect=interrupt_reference_once):
            with self.assertRaisesRegex(KeyboardInterrupt, "injected process interruption"):
                MODULE.complete_review(
                    skills,
                    mirrors,
                    self.registry,
                    self.skills,
                    workspace,
                    "alpha",
                    "example-source",
                    "2026-07-25",
                    True,
                )

        transaction_path = MODULE.completion_transaction_path(workspace)
        self.assertTrue(transaction_path.is_file())
        self.assertNotEqual(self.registry.read_bytes(), original_registry)
        completed = MODULE.complete_review(
            skills,
            mirrors,
            self.registry,
            self.skills,
            workspace,
            "alpha",
            "example-source",
            "2026-07-25",
            True,
        )
        self.assertEqual(completed["status"], "completed")
        self.assertFalse(transaction_path.exists())
        self.assertEqual(MODULE.load_sources(self.registry)[0].sources[0].accepted_commit, head)

    def test_complete_review_retains_journal_when_rollback_fails(self) -> None:
        skills, mirrors = self.load()
        upstream = self.mirror / "skills" / "source-skill" / "SKILL.md"
        upstream.write_text("# source v2\n", encoding="utf-8")
        head = commit_all(self.mirror, "functional update")
        workspace = self.finalize_and_apply_candidate(skills, mirrors, head)
        reference_path = self.skills / "alpha" / "references" / "upstream-sources.md"
        original_atomic_write = MODULE.atomic_write_bytes
        original_restore = MODULE.restore_file
        failed_once = False

        def fail_reference_once(path: Path, payload: bytes) -> None:
            nonlocal failed_once
            if path == reference_path and not failed_once:
                failed_once = True
                raise OSError("injected reference write failure")
            original_atomic_write(path, payload)

        def fail_registry_restore(path: Path, original: bytes | None) -> None:
            if path == self.registry:
                raise OSError("injected registry restore failure")
            original_restore(path, original)

        with (
            patch.object(MODULE, "atomic_write_bytes", side_effect=fail_reference_once),
            patch.object(MODULE, "restore_file", side_effect=fail_registry_restore),
        ):
            with self.assertRaisesRegex(RuntimeError, "recovery failed"):
                MODULE.complete_review(
                    skills,
                    mirrors,
                    self.registry,
                    self.skills,
                    workspace,
                    "alpha",
                    "example-source",
                    "2026-07-25",
                    True,
                )

        transaction_path = MODULE.completion_transaction_path(workspace)
        journal = json.loads(transaction_path.read_text(encoding="utf-8"))
        self.assertEqual(journal["status"], "recovery_failed")
        self.assertEqual(journal["trigger_error"]["type"], "OSError")
        self.assertEqual(journal["trigger_error"]["message"], "injected reference write failure")
        self.assertTrue(any(str(self.registry) in error for error in journal["recovery_errors"]))

    def test_complete_review_rejects_target_drift_and_stale_upstream(self) -> None:
        skills, mirrors = self.load()
        upstream = self.mirror / "skills" / "source-skill" / "SKILL.md"
        upstream.write_text("# source v2\n", encoding="utf-8")
        head = commit_all(self.mirror, "functional update")
        workspace = self.finalize_and_apply_candidate(skills, mirrors, head)
        target = self.skills / "alpha" / "SKILL.md"
        applied_content = target.read_text(encoding="utf-8")
        target.write_text(applied_content + "unexpected\n", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "no longer matches"):
            MODULE.complete_review(
                skills,
                mirrors,
                self.registry,
                self.skills,
                workspace,
                "alpha",
                "example-source",
                "2026-07-25",
                True,
            )
        target.write_text(applied_content, encoding="utf-8")

        upstream.write_text("# source v3\n", encoding="utf-8")
        commit_all(self.mirror, "newer upstream update")
        with self.assertRaisesRegex(ValueError, "Upstream HEAD changed"):
            MODULE.complete_review(
                skills,
                mirrors,
                self.registry,
                self.skills,
                workspace,
                "alpha",
                "example-source",
                "2026-07-25",
                True,
            )
        self.assertEqual(MODULE.load_sources(self.registry)[0].sources[0].accepted_commit, self.baseline)
        context = json.loads((workspace / "review-context.json").read_text(encoding="utf-8"))
        self.assertEqual(context["candidate_status"], "applied_pending_retest")

    def test_complete_review_updates_multi_source_scope_as_one_transaction(self) -> None:
        skills, mirrors = self.load()
        skills, mirrors, second_mirror, secondary = self.add_second_source(skills, mirrors)
        registry_without_secondary = self.registry.read_text(encoding="utf-8")
        self.add_second_source_to_registry(secondary)
        complete_registry = self.registry.read_text(encoding="utf-8")

        upstream = self.mirror / "skills" / "source-skill" / "SKILL.md"
        upstream.write_text("# source v2\n", encoding="utf-8")
        primary_head = commit_all(self.mirror, "functional update")
        second_upstream = second_mirror / "skills" / "source-skill" / "SKILL.md"
        second_upstream.write_text("# second source v2\n", encoding="utf-8")
        second_head = commit_all(second_mirror, "second functional update")
        workspace = self.finalize_and_apply_candidate(
            skills,
            mirrors,
            primary_head,
            additional_sources=[("second-source", second_head)],
        )

        self.registry.write_text(registry_without_secondary, encoding="utf-8")
        before_failed_completion = self.registry.read_bytes()
        with self.assertRaisesRegex(ValueError, "missing from registry"):
            MODULE.complete_review(
                skills,
                mirrors,
                self.registry,
                self.skills,
                workspace,
                "alpha",
                "example-source",
                "2026-07-25",
                True,
            )
        self.assertEqual(self.registry.read_bytes(), before_failed_completion)
        self.assertEqual(MODULE.load_sources(self.registry)[0].sources[0].accepted_commit, self.baseline)

        self.registry.write_text(complete_registry, encoding="utf-8")
        completed = MODULE.complete_review(
            skills,
            mirrors,
            self.registry,
            self.skills,
            workspace,
            "alpha",
            "example-source",
            "2026-07-25",
            True,
        )
        self.assertEqual(completed["status"], "completed")
        alpha = MODULE.load_sources(self.registry)[0]
        accepted = {source.id: source for source in alpha.sources}
        self.assertEqual(accepted["example-source"].accepted_commit, primary_head)
        self.assertEqual(accepted["second-source"].accepted_commit, second_head)
        context = json.loads((workspace / "review-context.json").read_text(encoding="utf-8"))
        self.assertEqual(
            {item["source"] for item in context["accepted_sources"]},
            {"example-source", "second-source"},
        )

    def test_multi_source_candidate_is_grouped_and_checks_every_baseline(self) -> None:
        skills, mirrors = self.load()
        skills, mirrors, second_mirror, secondary = self.add_second_source(skills, mirrors)
        primary = skills[0].sources[0]

        upstream = self.mirror / "skills" / "source-skill" / "SKILL.md"
        upstream.write_text("# source v2\n", encoding="utf-8")
        primary_head = commit_all(self.mirror, "functional update")
        second_upstream = second_mirror / "skills" / "source-skill" / "SKILL.md"
        second_upstream.write_text("# second source v2\n", encoding="utf-8")
        second_head = commit_all(second_mirror, "second functional update")
        prepared = MODULE.prepare_review(
            skills,
            mirrors,
            self.skills,
            self.root / "reports",
            "2026-07-22",
            "alpha",
            "example-source",
            primary_head,
            additional_sources=[("second-source", second_head)],
        )
        self.assertEqual(prepared["status"], "prepared")
        workspace = Path(prepared["workspace"])
        context_path = workspace / "review-context.json"
        prepared_context = json.loads(context_path.read_text(encoding="utf-8"))
        self.assertEqual(
            [item["source"] for item in prepared_context["additional_sources"]],
            ["second-source"],
        )
        extra_evidence = workspace / prepared_context["additional_review_evidence"][0]
        self.assertTrue(extra_evidence.is_file())
        (workspace / "candidate_skill" / "SKILL.md").write_text(
            "---\nname: alpha\ndescription: combined\n---\n\n# alpha combined\n",
            encoding="utf-8",
        )
        (workspace / "benefit-assessment.md").write_text(
            "# 收益评估\n\n状态：两条来源均有可证明收益\n", encoding="utf-8"
        )
        (workspace / "test-report.md").write_text(
            "# 测试报告\n\n状态：组合候选通过\n", encoding="utf-8"
        )

        finalized = MODULE.finalize_review(
            skills,
            mirrors,
            self.skills,
            workspace,
            "alpha",
            "example-source",
            {
                "benefit_confirmed": True,
                "tests_passed": True,
                "license_ok": True,
                "risk_reviewed": True,
            },
        )
        self.assertEqual(finalized["status"], "awaiting_approval")
        duplicate = MODULE.prepare_review(
            skills,
            mirrors,
            self.skills,
            self.root / "reports",
            "2026-07-29",
            "alpha",
            "second-source",
            second_head,
        )
        self.assertEqual(duplicate["status"], "blocked_existing_skill_candidate")

        reports = self.root / "reports"
        weekly = MODULE.build_report(
            skills,
            mirrors,
            reports,
            "2026-07-29",
            reports / "state.json",
        )
        self.assertEqual(weekly["counts"]["awaiting_approval"], 2)
        self.assertEqual(weekly["awaiting_approval_skill_count"], 1)
        self.assertEqual(
            {row["review_workspace"] for row in weekly["sources"]},
            {str(workspace.resolve())},
        )
        weekly_markdown = (reports / "2026-07-29" / "summary.md").read_text(encoding="utf-8")
        self.assertEqual(weekly_markdown.count("### `alpha`"), 1)
        self.assertIn("`example-source`", weekly_markdown)
        self.assertIn("`second-source`", weekly_markdown)

        original_extra_evidence = extra_evidence.read_text(encoding="utf-8")
        extra_evidence.write_text(original_extra_evidence + "tampered\n", encoding="utf-8")
        invalidated = MODULE.build_report(
            skills,
            mirrors,
            reports,
            "2026-08-05",
            reports / "state.json",
        )
        self.assertNotIn("awaiting_approval", invalidated["counts"])
        self.assertEqual(invalidated["awaiting_approval_skill_count"], 0)
        with self.assertRaisesRegex(ValueError, "Review evidence changed"):
            MODULE.apply_review(
                skills,
                mirrors,
                self.skills,
                workspace,
                "alpha",
                "example-source",
                True,
                "User approved the combined skill candidate.",
            )
        extra_evidence.write_text(original_extra_evidence, encoding="utf-8", newline="\n")

        finalized_context = json.loads(context_path.read_text(encoding="utf-8"))
        removed_source_context = json.loads(json.dumps(finalized_context))
        removed_source_context["additional_sources"] = []
        context_path.write_text(json.dumps(removed_source_context, indent=2), encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "Review source scope changed"):
            MODULE.apply_review(
                skills,
                mirrors,
                self.skills,
                workspace,
                "alpha",
                "example-source",
                True,
                "User approved the combined skill candidate.",
            )
        context_path.write_text(json.dumps(finalized_context, indent=2), encoding="utf-8")

        changed_secondary = MODULE.SourceRecord(
            **{**secondary.__dict__, "accepted_commit": second_head}
        )
        changed_skill = MODULE.SkillRecord(
            **{**skills[0].__dict__, "sources": (primary, changed_secondary)}
        )
        with self.assertRaisesRegex(ValueError, "Accepted baseline changed for second-source"):
            MODULE.apply_review(
                [changed_skill, *skills[1:]],
                mirrors,
                self.skills,
                workspace,
                "alpha",
                "example-source",
                True,
                "User approved the combined skill candidate.",
            )

        applied = MODULE.apply_review(
            skills,
            mirrors,
            self.skills,
            workspace,
            "alpha",
            "example-source",
            True,
            "User approved the combined skill candidate.",
        )
        self.assertEqual(applied["status"], "applied_pending_retest")
        self.assertIn("alpha combined", (self.skills / "alpha" / "SKILL.md").read_text(encoding="utf-8"))

    def test_multi_source_candidate_is_atomic_and_stale_candidate_can_be_recreated(self) -> None:
        skills, mirrors = self.load()
        skills, mirrors, second_mirror, _ = self.add_second_source(skills, mirrors)
        upstream = self.mirror / "skills" / "source-skill" / "SKILL.md"
        upstream.write_text("# source v2\n", encoding="utf-8")
        primary_head = commit_all(self.mirror, "functional update")
        second_upstream = second_mirror / "skills" / "source-skill" / "SKILL.md"
        second_upstream.write_text("# second source v2\n", encoding="utf-8")
        second_head = commit_all(second_mirror, "second functional update")
        reports = self.root / "reports"
        prepared = MODULE.prepare_review(
            skills,
            mirrors,
            self.skills,
            reports,
            "2026-07-22",
            "alpha",
            "example-source",
            primary_head,
            additional_sources=[("second-source", second_head)],
        )
        workspace = Path(prepared["workspace"])
        (workspace / "candidate_skill" / "SKILL.md").write_text(
            "---\nname: alpha\ndescription: combined\n---\n\n# alpha combined\n",
            encoding="utf-8",
        )
        (workspace / "benefit-assessment.md").write_text(
            "# 收益评估\n\n状态：有可证明收益\n", encoding="utf-8"
        )
        (workspace / "test-report.md").write_text(
            "# 测试报告\n\n状态：通过\n", encoding="utf-8"
        )
        finalized = MODULE.finalize_review(
            skills,
            mirrors,
            self.skills,
            workspace,
            "alpha",
            "example-source",
            {
                "benefit_confirmed": True,
                "tests_passed": True,
                "license_ok": True,
                "risk_reviewed": True,
            },
        )
        self.assertEqual(finalized["status"], "awaiting_approval")

        second_upstream.write_text("# second source v3\n", encoding="utf-8")
        second_new_head = commit_all(second_mirror, "second source moved ahead")
        weekly = MODULE.build_report(
            skills,
            mirrors,
            reports,
            "2026-07-29",
            reports / "state.json",
        )
        self.assertEqual(weekly["awaiting_approval_skill_count"], 0)
        self.assertTrue(all(row["status"] != "awaiting_approval" for row in weekly["sources"]))

        recreated = MODULE.prepare_review(
            skills,
            mirrors,
            self.skills,
            reports,
            "2026-08-05",
            "alpha",
            "example-source",
            primary_head,
            additional_sources=[("second-source", second_new_head)],
        )
        self.assertEqual(recreated["status"], "prepared")

    def test_multi_source_prepare_blocks_license_change(self) -> None:
        skills, mirrors = self.load()
        skills, mirrors, second_mirror, _ = self.add_second_source(skills, mirrors)
        upstream = self.mirror / "skills" / "source-skill" / "SKILL.md"
        upstream.write_text("# source v2\n", encoding="utf-8")
        primary_head = commit_all(self.mirror, "functional update")
        (second_mirror / "LICENSE").write_text("Apache-2.0\n", encoding="utf-8")
        second_head = commit_all(second_mirror, "license change")

        blocked = MODULE.prepare_review(
            skills,
            mirrors,
            self.skills,
            self.root / "reports",
            "2026-07-22",
            "alpha",
            "example-source",
            primary_head,
            additional_sources=[("second-source", second_head)],
        )
        self.assertEqual(blocked["status"], "blocked_license_review_required")
        self.assertEqual(blocked["source"], "second-source")


if __name__ == "__main__":
    unittest.main()

"""Offline regression coverage for explicitly launched, task-owned PowerPoint."""

from __future__ import annotations

import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, PropertyMock, patch

from test_office_native_gate import FakeComRuntime, FakePowerPoint, FakePresentation, native_gate as gate


class DisconnectedError(RuntimeError):
    hresult = -2147417848


def disconnected_failure(hresult=-2147417848) -> Exception:
    underlying = DisconnectedError("RPC_E_DISCONNECTED")
    underlying.hresult = hresult
    wrapped = RuntimeError("intermediate COM wrapper")
    wrapped.__cause__ = underlying
    failure = gate.OwnershipFailure("collection unavailable")
    failure.__cause__ = wrapped
    return failure


class DirectPowerPointTests(unittest.TestCase):
    def test_unique_original_process_is_required(self):
        child = Mock(pid=123)
        child.poll.return_value = None
        for output, accepted in (
            (b'"POWERPNT.EXE","123","Console","1","100 K"', True),
            (b'"POWERPNT.EXE","124","Console","1","100 K"', False),
            (b'"POWERPNT.EXE","123"\n"POWERPNT.EXE","124"', False),
            (b'INFO: No tasks are running', False),
        ):
            with self.subTest(output=output), patch.object(gate.subprocess, "run", return_value=Mock(returncode=0, stdout=output)):
                if accepted:
                    gate._require_unique_powerpoint_process(child)
                else:
                    with self.assertRaises(gate.OwnershipFailure):
                        gate._require_unique_powerpoint_process(child)

    def test_exited_child_or_failed_enumeration_cannot_bind(self):
        for exit_code, returncode in ((0, 0), (None, 1)):
            child = Mock(pid=123)
            child.poll.return_value = exit_code
            with patch.object(gate.subprocess, "run", return_value=Mock(returncode=returncode, stdout=b'"POWERPNT.EXE","123"')):
                with self.assertRaises(gate.OwnershipFailure):
                    gate._require_unique_powerpoint_process(child)

    def owner(self, *, exit_code=0, identity=True, completed=True, process=True):
        child = Mock()
        child.wait.return_value = exit_code
        app = FakePowerPoint()
        owner = gate.OwnedApplication(
            app,
            "Presentations",
            exclusive_at_start=True,
            process=child if process else None,
            identity_verified=identity,
            operation_completed=completed,
        )
        return owner, child, app

    def test_completed_bound_process_exits_cleanly_after_disconnect(self):
        owner, child, app = self.owner()
        with patch.object(gate, "_collection_count", side_effect=disconnected_failure()):
            gate.quit_owned_application(owner)
        child.wait.assert_called_once_with(timeout=3)
        self.assertEqual(owner.metadata["cleanup"], "self_exited")
        self.assertFalse(owner.created_by_task)
        self.assertFalse(owner.quit_performed)
        self.assertEqual(app.quit_calls, 0)

    @staticmethod
    def exit_cases():
        return (
            ({}, None, True),
            ({"completed": False}, None, False),
            ({"identity": False}, None, False),
            ({"process": False}, None, False),
            ({"exit_code": 1}, None, False),
            ({}, subprocess.TimeoutExpired("POWERPNT.EXE", 3), False),
            ({}, OSError("process handle unavailable"), False),
        )

    def test_missing_presentation_count_requires_completed_owned_clean_exit(self):
        for kwargs, wait_error, accepted in self.exit_cases():
            with self.subTest(kwargs=kwargs, wait_error=wait_error):
                owner, child, app = self.owner(**kwargs)
                child.wait.side_effect = wait_error
                with patch.object(type(app.Presentations), "Count", new_callable=PropertyMock,
                                  side_effect=AttributeError("<unknown>.Count")):
                    if accepted:
                        gate.quit_owned_application(owner)
                        child.wait.assert_called_once_with(timeout=3)
                        self.assertEqual(owner.metadata["cleanup"], "self_exited")
                        self.assertEqual(owner.metadata["cleanup_exit_code"], 0)
                        self.assertIn("AttributeError", owner.metadata["cleanup_reason"])
                        self.assertNotIn("cleanup_hresult", owner.metadata)
                        self.assertFalse(owner.created_by_task)
                    else:
                        with self.assertRaises(gate.OwnershipFailure):
                            gate.quit_owned_application(owner)
                        self.assertNotIn("cleanup", owner.metadata)
                self.assertEqual(app.quit_calls, 0)

    def test_any_powerpoint_teardown_com_error_succeeds_only_on_clean_bound_exit(self):
        class com_error(Exception):
            pass

        e_nointerface_args = com_error(-2147467262, "No such interface supported", None, None)
        for label, target, err, expected_hresult in (
            ("e_nointerface_hresult", "Count", disconnected_failure(-2147467262), -2147467262),
            ("e_nointerface_com_error_args", "Count", e_nointerface_args, -2147467262),
            ("attribute_error_on_count", "Count", AttributeError("unrelated.Count"), None),
            ("quit_teardown_error", "Quit", e_nointerface_args, -2147467262),
        ):
            for kwargs, wait_error, accepted in self.exit_cases():
                with self.subTest(label=label, kwargs=kwargs, wait_error=wait_error):
                    owner, child, app = self.owner(**kwargs)
                    child.wait.side_effect = wait_error
                    if target == "Quit":
                        ctx = patch.object(app, "Quit", side_effect=err)
                    elif isinstance(err, gate.OwnershipFailure):
                        ctx = patch.object(gate, "_collection_count", side_effect=err)
                    else:
                        ctx = patch.object(type(app.Presentations), "Count", new_callable=PropertyMock, side_effect=err)
                    with ctx:
                        if accepted:
                            gate.quit_owned_application(owner)
                            child.wait.assert_called_once_with(timeout=3)
                            self.assertEqual(owner.metadata["cleanup"], "self_exited")
                            self.assertEqual(owner.metadata["cleanup_exit_code"], 0)
                            if expected_hresult is not None:
                                self.assertEqual(owner.metadata["cleanup_hresult"], expected_hresult)
                            else:
                                self.assertIn("AttributeError", owner.metadata["cleanup_reason"])
                            self.assertFalse(owner.created_by_task)
                        else:
                            with self.assertRaises(gate.OwnershipFailure):
                                gate.quit_owned_application(owner)
                            self.assertNotIn("cleanup", owner.metadata)

    def test_non_powerpoint_collection_never_uses_powerpoint_self_exit(self):
        owner, child, app = self.owner()
        owner.collection_name = "Documents"
        app.Documents = app.Presentations
        with patch.object(type(app.Presentations), "Count", new_callable=PropertyMock,
                          side_effect=AttributeError("<unknown>.Count")):
            with self.assertRaises(gate.OwnershipFailure):
                gate.quit_owned_application(owner)
        child.wait.assert_not_called()

    def test_alive_process_after_disconnect_is_not_success(self):
        owner, child, app = self.owner()
        child.wait.side_effect = subprocess.TimeoutExpired("POWERPNT.EXE", 3)
        with patch.object(gate, "_collection_count", side_effect=disconnected_failure()):
            with self.assertRaises(gate.OwnershipFailure):
                gate.quit_owned_application(owner)
        self.assertNotEqual(owner.metadata.get("cleanup"), "self_exited")
        self.assertTrue(owner.created_by_task)
        self.assertEqual(app.quit_calls, 0)

    def test_rpc_unavailable_requires_completed_owned_clean_exit(self):
        for kwargs, wait_error, accepted in self.exit_cases():
            with self.subTest(kwargs=kwargs, wait_error=wait_error):
                owner, child, app = self.owner(**kwargs)
                child.wait.side_effect = wait_error
                with patch.object(gate, "_collection_count", side_effect=disconnected_failure(-2147023174)):
                    if accepted:
                        gate.quit_owned_application(owner)
                        self.assertEqual(owner.metadata["cleanup_exit_code"], 0)
                        self.assertEqual(owner.metadata["cleanup_hresult"], -2147023174)
                        self.assertFalse(owner.created_by_task)
                    else:
                        with self.assertRaises(gate.OwnershipFailure):
                            gate.quit_owned_application(owner)
                        self.assertNotEqual(owner.metadata.get("cleanup"), "self_exited")
                self.assertEqual(app.quit_calls, 0)

    def test_abnormal_exit_after_disconnect_is_not_success(self):
        for code in (1, -1, 3221225477):
            with self.subTest(exit_code=code):
                owner, child, app = self.owner(exit_code=code)
                with patch.object(gate, "_collection_count", side_effect=disconnected_failure()):
                    with self.assertRaises(gate.OwnershipFailure):
                        gate.quit_owned_application(owner)
                self.assertNotEqual(owner.metadata.get("cleanup"), "self_exited")
                self.assertEqual(app.quit_calls, 0)

    def test_unknown_exit_state_is_not_success(self):
        owner, child, app = self.owner()
        child.wait.side_effect = OSError("process handle unavailable")
        with patch.object(gate, "_collection_count", side_effect=disconnected_failure()):
            with self.assertRaises(gate.OwnershipFailure):
                gate.quit_owned_application(owner)
        self.assertNotEqual(owner.metadata.get("cleanup"), "self_exited")
        self.assertEqual(app.quit_calls, 0)

    def test_unbound_or_incomplete_operation_cannot_use_exit_exception(self):
        for kwargs in ({"identity": False}, {"completed": False}, {"process": False}):
            with self.subTest(kwargs=kwargs):
                owner, child, app = self.owner(**kwargs)
                with patch.object(gate, "_collection_count", side_effect=disconnected_failure()):
                    with self.assertRaises(gate.OwnershipFailure):
                        gate.quit_owned_application(owner)
                child.wait.assert_not_called()
                self.assertEqual(app.quit_calls, 0)

    def test_unowned_or_initially_nonexclusive_instance_is_never_quit(self):
        for field in ("created_by_task", "exclusive_at_start"):
            with self.subTest(field=field):
                owner, child, app = self.owner()
                setattr(owner, field, False)
                with self.assertRaises(gate.OwnershipFailure):
                    gate.quit_owned_application(owner)
                child.wait.assert_not_called()
                self.assertEqual(app.quit_calls, 0)

    def test_other_com_failure_on_live_process_fails_closed(self):
        owner, child, app = self.owner()
        child.wait.side_effect = subprocess.TimeoutExpired("POWERPNT.EXE", 3)
        failure = gate.OwnershipFailure("permission denied")
        failure.__cause__ = OSError("unrelated failure")
        with patch.object(gate, "_collection_count", side_effect=failure):
            with self.assertRaises(gate.OwnershipFailure):
                gate.quit_owned_application(owner)
        child.wait.assert_called_once_with(timeout=3)
        self.assertNotIn("cleanup", owner.metadata)
        self.assertEqual(app.quit_calls, 0)

    def test_empty_connected_instance_uses_normal_quit(self):
        owner, child, app = self.owner()
        gate.quit_owned_application(owner)
        self.assertEqual(app.quit_calls, 1)
        self.assertTrue(owner.quit_performed)
        child.wait.assert_not_called()

    def test_document_remaining_refuses_quit(self):
        owner, child, app = self.owner()
        app.Presentations.items.append(object())
        with self.assertRaises(gate.OwnershipFailure):
            gate.quit_owned_application(owner)
        self.assertEqual(app.quit_calls, 0)
        child.wait.assert_not_called()

    def test_cleanup_failure_still_uninitializes_com(self):
        app = FakePowerPoint()
        app.Quit = Mock(side_effect=RuntimeError("Quit failed"))
        runtime = FakeComRuntime()
        with self.assertRaises(gate.OwnershipFailure):
            with gate.owned_application(
                gate.FORMAT_SPECS["pptx"],
                dispatch_ex=lambda _: app,
                com_runtime=runtime,
            ):
                pass
        self.assertEqual(runtime.initialize_calls, 1)
        self.assertEqual(runtime.uninitialize_calls, 1)

    def test_explicit_executable_uses_launcher_and_keeps_bound_process(self):
        app = FakePowerPoint()
        app.Path = "C:/verified/Microsoft Office"
        app.Version = "16.0"
        child = Mock()
        runtime = FakeComRuntime()
        dispatch = Mock(side_effect=AssertionError("default activation forbidden"))
        exe = Path("C:/verified/Microsoft Office/POWERPNT.EXE")
        with patch.object(gate, "launch_microsoft_powerpoint", return_value=(app, child)) as launch:
            with gate.owned_application(
                gate.FORMAT_SPECS["pptx"],
                dispatch_ex=dispatch,
                com_runtime=runtime,
                powerpoint_executable=exe,
            ) as (actual, owner):
                self.assertIs(actual, app)
                self.assertIs(owner.process, child)
                self.assertTrue(owner.identity_verified)
                self.assertFalse(owner.operation_completed)
            launch.assert_called_once_with(exe)
        dispatch.assert_not_called()
        self.assertEqual(app.quit_calls, 1)
        self.assertEqual(runtime.uninitialize_calls, 1)

    def test_default_powerpoint_activation_does_not_use_direct_launcher(self):
        app = FakePowerPoint()
        runtime = FakeComRuntime()
        with patch.object(gate, "launch_microsoft_powerpoint") as launch:
            with gate.owned_application(
                gate.FORMAT_SPECS["pptx"],
                dispatch_ex=lambda _: app,
                com_runtime=runtime,
            ) as (_, owner):
                self.assertIsNone(owner.process)
                self.assertFalse(owner.identity_verified)
            launch.assert_not_called()

    def test_explicit_executable_is_rejected_for_word_and_excel_before_activation(self):
        for format_name in ("docx", "xlsx"):
            with self.subTest(format=format_name), tempfile.TemporaryDirectory() as directory:
                source = Path(directory) / f"sample.{format_name}"
                source.write_bytes(b"unchanged original")
                probe = Mock(side_effect=AssertionError("preflight must reject before process probe"))
                runtime = FakeComRuntime()
                with patch.object(gate, "launch_microsoft_powerpoint") as launch:
                    result = gate.check_file(
                        source, format_name, allow_office_com=True,
                        process_probe=probe, com_runtime=runtime,
                        powerpoint_executable=Path("C:/verified/POWERPNT.EXE"),
                    )
                self.assertFalse(result["ok"])
                self.assertEqual(result["status"], "UNVERIFIED")
                self.assertEqual(result["phase"], "preflight")
                self.assertIn("PPTX-only", result["error"])
                self.assertEqual(result["source_sha256_before"], result["source_sha256_after"])
                self.assertEqual(runtime.initialize_calls, 0)
                probe.assert_not_called()
                launch.assert_not_called()

    def test_explicit_executable_and_dispatch_injection_are_mutually_exclusive(self):
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "sample.pptx"
            source.write_bytes(b"unchanged original")
            probe = Mock(side_effect=AssertionError("preflight must reject before process probe"))
            dispatch = Mock(side_effect=AssertionError("must not dispatch"))
            runtime = FakeComRuntime()
            with patch.object(gate, "launch_microsoft_powerpoint") as launch:
                result = gate.check_file(
                    source, "pptx", allow_office_com=True,
                    process_probe=probe, dispatch_ex=dispatch, com_runtime=runtime,
                    powerpoint_executable=Path("C:/verified/POWERPNT.EXE"),
                )
            self.assertFalse(result["ok"])
            self.assertEqual(result["status"], "UNVERIFIED")
            self.assertEqual(result["phase"], "preflight")
            self.assertIn("cannot be combined", result["error"])
            self.assertEqual(result["source_sha256_before"], result["source_sha256_after"])
            self.assertEqual(runtime.initialize_calls, 0)
            probe.assert_not_called()
            dispatch.assert_not_called()
            launch.assert_not_called()

    def test_check_file_preserves_render_evidence_when_cleanup_fails(self):
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "sample.pptx"
            source.write_bytes(b"unchanged original")
            app = FakePowerPoint(slide_count=2)
            app.Quit = Mock(side_effect=RuntimeError("Quit failed"))
            runtime = FakeComRuntime()
            result = gate.check_file(
                source, "pptx", allow_office_com=True, require_render=True,
                process_probe=lambda _: False, dispatch_ex=lambda _: app,
                com_runtime=runtime,
            )
            self.assertFalse(result["ok"])
            self.assertEqual(result["status"], "UNVERIFIED")
            self.assertEqual(result["phase"], "cleanup")
            self.assertTrue(result["details"]["native_open"])
            self.assertEqual(result["details"]["native_render"]["files"], 2)
            self.assertEqual(result["source_sha256_before"], result["source_sha256_after"])
            self.assertEqual(source.read_bytes(), b"unchanged original")
            self.assertEqual(runtime.uninitialize_calls, 1)

    def test_check_file_only_marks_completed_after_successful_open_render_and_close(self):
        for options, status in (
            ({}, "PASS"),
            ({"open_error": OSError("open failed")}, "FAIL_OPEN"),
            ({"export_error": OSError("export failed")}, "FAIL_RENDER"),
        ):
            with self.subTest(options=options), tempfile.TemporaryDirectory() as directory:
                source = Path(directory) / "sample.pptx"
                source.write_bytes(b"unchanged original")
                app = FakePowerPoint(**options)
                owners = []
                original_quit = gate.quit_owned_application

                def capture(owner):
                    owners.append(owner.operation_completed)
                    original_quit(owner)

                with patch.object(gate, "quit_owned_application", side_effect=capture):
                    result = gate.check_file(
                        source, "pptx", allow_office_com=True, require_render=True,
                        process_probe=lambda _: False, dispatch_ex=lambda _: app,
                        com_runtime=FakeComRuntime(),
                    )
                self.assertEqual(result["status"], status)
                self.assertEqual(owners, [status == "PASS"])

    def test_failed_document_close_cannot_mark_operation_completed(self):
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "sample.pptx"
            source.write_bytes(b"unchanged original")
            app = FakePowerPoint()
            completed = []
            original_quit = gate.quit_owned_application

            def capture(owner):
                completed.append(owner.operation_completed)
                original_quit(owner)

            with patch.object(FakePresentation, "Close", side_effect=RuntimeError("Close failed")):
                with patch.object(gate, "quit_owned_application", side_effect=capture):
                    result = gate.check_file(
                        source, "pptx", allow_office_com=True, require_render=True,
                        process_probe=lambda _: False, dispatch_ex=lambda _: app,
                        com_runtime=FakeComRuntime(),
                    )
            self.assertEqual(result["status"], "UNVERIFIED")
            self.assertEqual(result["phase"], "cleanup")
            self.assertEqual(completed, [False])
            self.assertEqual(app.quit_calls, 0)

    def test_wps_hijacked_powerpoint_com_is_rejected_and_empty_instance_quit(self):
        cases = (
            {"Path": r"C:\Users\demo\AppData\Local\Kingsoft\WPS Office\12.1\office6"},
            {"Name": "WPS Presentation"},
            {"Name": "ThirdParty Slides", "Path": r"C:\Program Files\ThirdParty\bin"},
        )
        for attrs in cases:
            with self.subTest(attrs=attrs), tempfile.TemporaryDirectory() as directory:
                source = Path(directory) / "sample.pptx"
                source.write_bytes(b"unchanged original")
                app = FakePowerPoint()
                for key, value in attrs.items():
                    setattr(app, key, value)
                runtime = FakeComRuntime()
                result = gate.check_file(
                    source, "pptx", allow_office_com=True,
                    process_probe=lambda _: False, dispatch_ex=lambda _: app,
                    com_runtime=runtime,
                )
                self.assertFalse(result["ok"])
                self.assertEqual(result["status"], "UNVERIFIED")
                self.assertEqual(result["phase"], "ownership")
                self.assertIn("--powerpoint-exe", result["error"])
                self.assertEqual(app.quit_calls, 1)
                self.assertEqual(runtime.uninitialize_calls, 1)
                if "Path" in attrs:
                    self.assertEqual(
                        result["details"]["application_lifecycle"]["application_path"],
                        attrs["Path"],
                    )

    def test_default_com_dispatch_verifies_microsoft_powerpnt_binary(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "sample.pptx"
            source.write_bytes(b"unchanged original")
            office_dir = root / "Office16"
            office_dir.mkdir()
            fake_exe = office_dir / "POWERPNT.EXE"

            # Missing POWERPNT.EXE in application.Path fails closed.
            app_missing_exe = FakePowerPoint()
            app_missing_exe.Name = "Microsoft PowerPoint"
            app_missing_exe.Path = str(office_dir)
            with patch.object(gate, "default_dispatch_ex", return_value=app_missing_exe):
                result = gate.check_file(
                    source, "pptx", allow_office_com=True,
                    process_probe=lambda _: False, com_runtime=FakeComRuntime(),
                )
            self.assertEqual(result["status"], "UNVERIFIED")
            self.assertEqual(result["phase"], "ownership")
            self.assertIn("does not contain POWERPNT.EXE", result["error"])
            self.assertEqual(app_missing_exe.quit_calls, 1)

            # Non-Microsoft POWERPNT.EXE fails closed.
            fake_exe.write_bytes(b"stub")
            app_non_ms = FakePowerPoint()
            app_non_ms.Name = "Microsoft PowerPoint"
            app_non_ms.Path = str(office_dir)
            with (
                patch.object(gate, "default_dispatch_ex", return_value=app_non_ms),
                patch.object(gate, "_is_microsoft_office_binary", return_value=False),
            ):
                result = gate.check_file(
                    source, "pptx", allow_office_com=True,
                    process_probe=lambda _: False, com_runtime=FakeComRuntime(),
                )
            self.assertEqual(result["status"], "UNVERIFIED")
            self.assertEqual(result["phase"], "ownership")
            self.assertIn("does not identify Microsoft Office", result["error"])
            self.assertEqual(app_non_ms.quit_calls, 1)

            # Verified Microsoft POWERPNT.EXE passes.
            app_ms = FakePowerPoint(slide_count=2)
            app_ms.Name = "Microsoft PowerPoint"
            app_ms.Path = str(office_dir)
            with (
                patch.object(gate, "default_dispatch_ex", return_value=app_ms),
                patch.object(gate, "_is_microsoft_office_binary", return_value=True),
            ):
                result = gate.check_file(
                    source, "pptx", allow_office_com=True,
                    process_probe=lambda _: False, com_runtime=FakeComRuntime(),
                )
            self.assertEqual(result["status"], "PASS")
            self.assertEqual(app_ms.quit_calls, 1)

    def test_open2007_no_repair_is_preferred_and_fails_closed_without_fallback(self):
        class Open2007Presentations:
            def __init__(self, app, *, open_error=None):
                self.app = app
                self.items = []
                self.open_error = open_error
                self.open2007_calls = []
                self.open_calls = []

            @property
            def Count(self):
                return len(self.items)

            def Open2007(self, path, read_only, untitled, with_window, open_and_repair):
                self.open2007_calls.append((path, read_only, untitled, with_window, open_and_repair))
                if self.open_error is not None:
                    raise self.open_error
                pres = FakePresentation(self.app, slide_count=2)
                self.items.append(pres)
                return pres

            def Open(self, *args):
                self.open_calls.append(args)
                raise AssertionError("Open must not be called when Open2007 is present")

        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "sample.pptx"
            source.write_bytes(b"unchanged original")

            # Clean open uses Open2007 with OpenAndRepair=0.
            app = FakePowerPoint()
            app.Presentations = Open2007Presentations(app)
            result = gate.check_file(
                source, "pptx", allow_office_com=True,
                process_probe=lambda _: False, dispatch_ex=lambda _: app,
                com_runtime=FakeComRuntime(),
            )
            self.assertEqual(result["status"], "PASS")
            self.assertEqual(result["details"]["open_method"], "Open2007(OpenAndRepair=False)")
            self.assertEqual(len(app.Presentations.open2007_calls), 1)
            self.assertEqual(app.Presentations.open2007_calls[0][1:], (-1, 0, 0, 0))
            self.assertEqual(app.Presentations.open_calls, [])

            # Corrupt open raises FAIL_OPEN immediately without calling Open.
            app_bad = FakePowerPoint()
            app_bad.Presentations = Open2007Presentations(
                app_bad, open_error=RuntimeError("PowerPoint could not open the file.")
            )
            result_bad = gate.check_file(
                source, "pptx", allow_office_com=True,
                process_probe=lambda _: False, dispatch_ex=lambda _: app_bad,
                com_runtime=FakeComRuntime(),
            )
            self.assertEqual(result_bad["status"], "FAIL_OPEN")
            self.assertEqual(result_bad["phase"], "open")
            self.assertEqual(len(app_bad.Presentations.open2007_calls), 1)
            self.assertEqual(app_bad.Presentations.open_calls, [])


if __name__ == "__main__":
    unittest.main()

from __future__ import annotations

import io
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

from institutional_access.browser import BrowserError
from institutional_access.cli import (
    main,
    observe_and_continue,
    reconcile_created_tab,
    session_summary,
    continue_browser_access,
    handoff,
    resume,
    build_parser,
)
from institutional_access.providers import IEEE
from institutional_access.session_store import FileSessionStore


class _FakeClient:
    def __init__(self, *, task="active", url="", state=None):
        self._task = task
        self._url = url
        self._state = state or {}
        self.handoff_calls = []
        self.page_reads = 0

    def task(self):
        return {"state": self._task}

    def tab(self, _target_id):
        return {"url": self._url, "title": "Test"}

    def handoff(self, target_id):
        self.handoff_calls.append(target_id)
        self._task = "handoff"
        return {"state": "handoff"}

    def wait_load(self, _target_id, timeout_ms=15000):
        return None

    def eval(self, _target_id, _expression, **_kwargs):
        self.page_reads += 1
        return self._state

    def access(self, _target_id, *, allow_autofill=True):
        self.page_reads += 1
        if self._state.get("challenge"):
            return {"state": "challenge", "failureCode": "challenge", "handoffRequired": False, "interactionRequired": True}
        if self._state.get("personal_attribute_consent"):
            return {"state": "attribute_consent_required", "failureCode": "attribute_consent_required",
                    "handoffRequired": True, "reason": "personal_attributes", "blockedCategories": ["email"]}
        if self._state.get("strong_auth"):
            return {"state": "user_handoff_required", "failureCode": "user_handoff_required", "handoffRequired": True}
        return {"state": "auth_required", "failureCode": "auth_required", "handoffRequired": False, "interactionRequired": True}

    def snapshot(self, _target_id):
        return {"nodes": []}


class _UnknownCreateClient:
    def __init__(self):
        self.navigate_calls = 0
        self._url = ""

    def tabs(self):
        return [{"targetId": "target", "url": self._url}]

    def tab(self, _target_id):
        return {"targetId": "target", "url": self._url}

    def navigate(self, _target_id, url):
        self.navigate_calls += 1
        self._url = url
        return {"ok": True}


class CliStateTests(unittest.TestCase):
    def test_value_error_reason_is_returned_to_caller(self):
        class _Args:
            session = "test"
            handler = staticmethod(lambda _args: (_ for _ in ()).throw(ValueError("DOI is invalid")))

        class _Parser:
            def parse_args(self):
                return _Args()

        output = io.StringIO()
        with patch("institutional_access.cli.build_parser", return_value=_Parser()), patch(
            "institutional_access.cli.session_lock"
        ), redirect_stdout(output):
            code = main()
        self.assertEqual(code, 1)
        self.assertEqual(
            json.loads(output.getvalue()),
            {"stage": "operation_failed", "reason": "DOI is invalid"},
        )

    def session(self):
        return {
            "schemaVersion": 1,
            "sessionId": "test",
            "provider": "ieee",
            "requestedArticle": "https://ieeexplore.ieee.org/document/123/",
            "doi": "10.1109/test.2026.1",
            "browser": "edge",
            "proxyUrl": "http://127.0.0.1:3456",
            "taskId": "task",
            "taskToken": "secret-not-output",
            "targetId": "target",
            "stage": "starting",
            "createdAt": "now",
            "updatedAt": "now",
        }

    def test_school_page_delegates_to_web_access(self):
        with tempfile.TemporaryDirectory() as root:
            store = FileSessionStore(Path(root))
            session = self.session()
            store.write("test", session)
            client = _FakeClient(url="https://idp.example.edu/login")
            result = observe_and_continue(
                store,
                session,
                client,
                IEEE,
                Path(root) / "paper.pdf",
                after_user_login=False,
            )
            self.assertEqual(result["stage"], "user_login_required")
            self.assertEqual(client.handoff_calls, [])
            self.assertEqual(store.read("test")["stage"], "user_login_required")

    def test_unknown_create_reconciles_one_owned_blank_tab(self):
        client = _UnknownCreateClient()
        requested = "https://ieeexplore.ieee.org/document/123/"
        result = reconcile_created_tab(client, requested, timeout_seconds=10)
        self.assertEqual(result["targetId"], "target")
        self.assertEqual(result["url"], requested)
        self.assertEqual(client.navigate_calls, 1)

    def test_handoff_never_reads_page(self):
        with tempfile.TemporaryDirectory() as root:
            store = FileSessionStore(Path(root))
            session = self.session()
            session["stage"] = "user_login_required"
            store.write("test", session)
            client = _FakeClient(task="handoff", url="https://idp.example.edu/login")
            result = observe_and_continue(
                store,
                session,
                client,
                IEEE,
                Path(root) / "paper.pdf",
                after_user_login=False,
            )
            self.assertEqual(result["stage"], "user_login_required")
            self.assertEqual(client.page_reads, 0)

    def test_user_return_without_access_is_not_success(self):
        with tempfile.TemporaryDirectory() as root:
            store = FileSessionStore(Path(root))
            session = self.session()
            store.write("test", session)
            state = {
                "readyState": "complete",
                "host": IEEE.host,
                "path": "/document/123/",
                "href": session["requestedArticle"],
                "title": "Article",
                "contentType": "text/html",
                "text": "",
                "meta": {"citation_doi": session["doi"]},
                "links": [],
                "embeds": [],
                "challenge": False,
                "accessSignals": [],
                "loginSignals": [],
                "denialSignals": ["You do not have access"],
                "openAccessSignals": [],
            }
            client = _FakeClient(url=session["requestedArticle"], state=state)
            result = observe_and_continue(
                store,
                session,
                client,
                IEEE,
                Path(root) / "paper.pdf",
                after_user_login=True,
            )
            self.assertEqual(result["stage"], "access_unavailable")
            self.assertFalse((Path(root) / "paper.pdf").exists())

    def test_publisher_challenge_delegates_without_user_handoff(self):
        with tempfile.TemporaryDirectory() as root:
            store = FileSessionStore(Path(root))
            session = self.session()
            store.write("test", session)
            state = {
                "readyState": "complete",
                "host": IEEE.host,
                "path": "/document/123/",
                "href": session["requestedArticle"],
                "title": "Security check",
                "contentType": "text/html",
                "text": "",
                "meta": {"citation_doi": session["doi"]},
                "links": [],
                "embeds": [],
                "challenge": True,
                "accessSignals": [],
                "loginSignals": [],
                "denialSignals": [],
                "openAccessSignals": [],
            }
            client = _FakeClient(url=session["requestedArticle"], state=state)
            result = observe_and_continue(
                store,
                session,
                client,
                IEEE,
                Path(root) / "paper.pdf",
                after_user_login=False,
            )
            self.assertEqual(result["stage"], "publisher_verification")
            self.assertEqual(client.handoff_calls, [])

    def test_same_host_login_still_requires_access_readback(self):
        with tempfile.TemporaryDirectory() as root:
            store = FileSessionStore(Path(root))
            session = self.session()
            store.write("test", session)
            state = {
                "readyState": "complete",
                "host": IEEE.host,
                "path": "/document/123/",
                "href": session["requestedArticle"],
                "title": "Article",
                "contentType": "text/html",
                "text": "",
                "meta": {"citation_doi": session["doi"]},
                "links": [],
                "embeds": [],
                "challenge": False,
                "accessSignals": [],
                "loginSignals": ["Institutional Sign In"],
                "denialSignals": ["Sign in to access"],
                "openAccessSignals": [],
            }
            client = _FakeClient(url=session["requestedArticle"], state=state)
            result = observe_and_continue(
                store,
                session,
                client,
                IEEE,
                Path(root) / "paper.pdf",
                after_user_login=True,
            )
            self.assertEqual(result["stage"], "user_login_required")
            self.assertEqual(client.handoff_calls, [])

    def test_strong_authentication_enters_real_handoff_automatically(self):
        with tempfile.TemporaryDirectory() as root:
            store = FileSessionStore(Path(root))
            session = self.session()
            client = _FakeClient(url="https://idp.example.edu/login", state={"strong_auth": True})
            result = continue_browser_access(store, session, client, allow_autofill=True)
            self.assertTrue(result["user_action_required"])
            self.assertEqual(client.handoff_calls, ["target"])
            self.assertEqual(result["failure_code"], "user_handoff_required")

    def test_personal_attribute_consent_is_handed_to_the_user(self):
        with tempfile.TemporaryDirectory() as root:
            store = FileSessionStore(Path(root))
            session = self.session()
            client = _FakeClient(url="https://idp.example.edu/idp/profile/SAML2/Redirect/SSO",
                                 state={"personal_attribute_consent": True})
            result = continue_browser_access(store, session, client, allow_autofill=True)
            self.assertTrue(result["user_action_required"])
            self.assertEqual(client.handoff_calls, ["target"])
            self.assertEqual(result["failure_code"], "attribute_consent_required")
            self.assertIn("提供所列信息", json.dumps(result, ensure_ascii=False))
            self.assertNotIn("短信", json.dumps(result, ensure_ascii=False))

    def test_routine_login_stays_active_for_web_access(self):
        with tempfile.TemporaryDirectory() as root:
            store = FileSessionStore(Path(root))
            session = self.session()
            client = _FakeClient(url="https://idp.example.edu/login")
            result = continue_browser_access(store, session, client, allow_autofill=True)
            self.assertFalse(result["user_action_required"])
            self.assertTrue(result["browser_interaction_required"])
            self.assertEqual(client.handoff_calls, [])
            self.assertEqual(client._task, "active")

    def test_explicit_ordinary_login_handoff_preserves_session_and_failure(self):
        from types import SimpleNamespace
        with tempfile.TemporaryDirectory() as root:
            store = FileSessionStore(Path(root))
            session = self.session()
            session['failure_code'] = 'auth_required'
            store.write('test', session)
            client = _FakeClient(url='https://idp.example.edu/login')
            with patch('institutional_access.cli.get_session_store', return_value=store), patch(
                'institutional_access.cli.browser_for_session', return_value=client
            ):
                first = handoff(SimpleNamespace(session='test'))
                second = handoff(SimpleNamespace(session='test'))
            self.assertEqual(client.handoff_calls, ['target'])
            self.assertEqual(client.page_reads, 0)
            self.assertEqual(client._task, 'handoff')
            self.assertTrue(first['user_action_required'])
            self.assertFalse(first['browser_interaction_required'])
            self.assertEqual(first['failure_code'], 'auth_required')
            self.assertEqual(second['stage'], 'user_login_required')
            self.assertEqual(store.read('test')['taskToken'], session['taskToken'])
            self.assertNotIn(session['taskToken'], json.dumps(first))
            self.assertIs(build_parser().parse_args(['handoff', '--session', 'test']).handler, handoff)

    def test_explicit_handoff_unknown_result_checks_task_without_reading_page(self):
        from types import SimpleNamespace
        class UnknownClient(_FakeClient):
            def handoff(self, target_id):
                super().handoff(target_id)
                raise BrowserError('UNKNOWN_RESULT', 'activation timed out')
        with tempfile.TemporaryDirectory() as root:
            store = FileSessionStore(Path(root))
            store.write('test', self.session())
            client = UnknownClient()
            with patch('institutional_access.cli.get_session_store', return_value=store), patch(
                'institutional_access.cli.browser_for_session', return_value=client
            ):
                result = handoff(SimpleNamespace(session='test'))
            self.assertTrue(result['user_action_required'])
            self.assertEqual(client.page_reads, 0)
            self.assertTrue(result['activation_unknown'])

    def test_explicit_handoff_can_select_the_verified_login_popup(self):
        from types import SimpleNamespace
        with tempfile.TemporaryDirectory() as root:
            store = FileSessionStore(Path(root))
            store.write('test', self.session())
            client = _FakeClient()
            with patch('institutional_access.cli.get_session_store', return_value=store), patch(
                'institutional_access.cli.browser_for_session', return_value=client
            ):
                handoff(SimpleNamespace(session='test', target_id='verified-login-popup'))
            self.assertEqual(client.handoff_calls, ['verified-login-popup'])
            self.assertEqual(store.read('test')['targetId'], 'verified-login-popup')
            self.assertEqual(client.page_reads, 0)

    def test_resume_refreshes_handoff_status_from_current_page(self):
        from types import SimpleNamespace

        class ResumeClient(_FakeClient):
            def resume(self):
                self._task = "active"

        for strong_auth in (False, True):
            with self.subTest(strong_auth=strong_auth), tempfile.TemporaryDirectory() as root:
                store = FileSessionStore(Path(root))
                session = self.session()
                session.update(userHandoffRequired=True, browserInteraction=True,
                               failure_code="stale_login_failure", instruction="stale instruction",
                               activation_unknown=True, reason="stale reason")
                store.write("test", session)
                state = {"readyState": "complete", "host": IEEE.host,
                         "meta": {"citation_doi": session["doi"]},
                         "accessSignals": ["Access provided by Test Institution"]}
                url = session["requestedArticle"]
                if strong_auth:
                    state = {"strong_auth": True}
                    url = "https://idp.example.edu/login"
                client = ResumeClient(task="handoff", url=url, state=state)
                args = SimpleNamespace(session="test", doi=session["doi"], output=str(Path(root) / "paper.pdf"))
                with patch("institutional_access.cli.get_session_store", return_value=store), patch(
                    "institutional_access.cli.browser_for_session", return_value=client
                ):
                    result = resume(args)
                saved = store.read("test")
                self.assertEqual(result["user_action_required"], strong_auth)
                self.assertFalse(result["browser_interaction_required"])
                self.assertNotEqual(result["failure_code"], "stale_login_failure")
                self.assertNotEqual(saved.get("instruction"), "stale instruction")
                self.assertFalse(saved.get("activation_unknown"))
                self.assertEqual(client.handoff_calls, ["target"] if strong_auth else [])
                self.assertEqual(saved["taskId"], session["taskId"])
                if not strong_auth:
                    self.assertEqual(result["stage"], "institutional_access")
                    self.assertIsNone(result["failure_code"])
                    self.assertEqual(saved["accessEvidence"], "institutional")

    def test_status_summary_excludes_task_secrets_and_query_parameters(self):
        session = self.session()
        session["requestedArticle"] = (
            "https://ieeexplore.ieee.org/document/123/?token=secret-query"
        )
        result = session_summary(session)
        serialized = str(result)
        self.assertEqual(
            result["article"],
            "https://ieeexplore.ieee.org/document/123/",
        )
        for secret in ("secret-not-output", "task", "target", "3456", "secret-query"):
            self.assertNotIn(secret, serialized)


if __name__ == "__main__":
    unittest.main()

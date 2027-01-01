# Institutional access downloader

This optional module supports IEEE Xplore and Optica Publishing Group article
pages on Windows. `web-access` is the only browser execution layer; this module
handles publication identification, PDF identity/version validation and the
compatible `acquire`, `status`, `resume` and `complete` CLI workflow, plus an
explicit `handoff --session` command for an unresolved ordinary login. `finalize`
archives through the sibling `zotero-workspace-library` and closes the task only after
library readback passes.

The module does not capture, return, log or store school passwords, browser
passwords, cookies or authorization headers, and does not copy browser profiles.
By default, the module reuses the running Edge session in a new background tab.
Windows Credential Manager holds a short-lived Broker task token to resume the
same task. This token does not grant access to the publisher.

Run through the PowerShell wrapper:

```powershell
.\run.ps1 acquire --session SESSION --url ARTICLE_URL --doi DOI --output PDF
.\run.ps1 status --session SESSION
.\run.ps1 resume --session SESSION --doi DOI --output PDF
.\run.ps1 finalize --session SESSION --request VERIFIED_ARCHIVE_REQUEST.json
# complete remains available for an authorized cancellation or standalone closure
.\run.ps1 complete --session SESSION
```

`run.ps1` requires Python 3.10 or newer, creates a private Python environment under
`%LOCALAPPDATA%\PaperDownload\venv` and installs the pinned `pypdf` when needed.
The sibling `web-access` skill and Node.js 22 or newer are required for downloading.
Install the sibling `zotero-workspace-library` before using `finalize`; a missing shared
dependency is reported without restoring a separate implementation.

## Archive and closure recovery

`finalize` accepts the shared archive request and optional `--profile`,
`--base-url`, `--timeout`, `--state-dir` and `--policy` arguments. Verify the DOI,
PDF version and workspace collection first; the CLI also checks the session DOI,
output path and recorded file hash. An active task without a successful download
receipt must use `resume` first; renaming an unrelated local PDF does not complete
the download. Use CLI `status` for sanitized session state, never read the
credential session file. See the [shared contract](../../../zotero-workspace-library/references/contract.md).

Both `finalize` and the local-PDF business entry point
[`../zotero_archive.py`](../zotero_archive.py) use the shared identity resolver.
`--parent-key-source` defaults to `user`; use `assistant` only for a key supplied
by an assistant. A wrong assistant key is corrected only when the verified paper
has one unambiguous match in the same library. User target conflicts and ambiguous
candidates return `identity_review_required` without changing library content.
`--required-version` preserves the requested version; a mismatch or unverified
PDF identity prevents archive and closure. PDF text checks supplement the business
review of authors, source and publication version. The corrected request is frozen
in the finalization receipt. An original unknown operation is reconciled before
any correction; closure retries never archive again.

The nonsecret finalization receipt is saved under
`%LOCALAPPDATA%/PaperDownload/finalizations`. Archive failure or an unknown result
keeps the original browser task and returns the shared operation ID. Inspect that
same operation and resume it only after its original attempt has ended, then run
the same `finalize` again. A durable `archive_completed_closure_pending` receipt
means subsequent calls retry only task closure, even if Zotero is unavailable.
The credential session is deleted after the completed receipt has been committed.
Exit code 0 means completion, 2 means unfinished, and 1 means an input or dependency error.

## Browser execution contract

The module passes `--mode existing` by default. The daily Edge must be running
with remote debugging enabled. The Broker at `127.0.0.1:3456` discovers the
CDP port from `DevToolsActivePort`. The module runs the following preflight.

```powershell
node <web-access>\scripts\check-deps.mjs --browser edge --mode existing --json
```

For isolation, set `PAPER_DOWNLOAD_BROWSER_MODE=managed`. The module then
passes `--mode managed` to use a separate Edge profile, CDP port `9222` and
Broker `127.0.0.1:3458`. Neither mode falls back to the other. Chrome uses
Broker `127.0.0.1:3457` and is outside this Edge-only module.

Before creating a task, require `ready:true`, the requested Edge mode in
`browserMode`, the correct browser identity and a passed control probe.
An HTTP `/json/version` 404 alone does not mean CDP is unavailable.
`web-access` verifies the WebSocket and background-tab control.
This module never launches, repairs or reconnects a browser itself.

Each session has its own Broker task, token and new background tab. This module
does not search for or claim user-owned tabs. If the user explicitly asks to use
an already-open article, first confirm its publisher host or page title and let
`web-access` select and verify it. `complete` closes pages created by the module;
any page claimed through `web-access` is released without being closed. It does
not stop the Broker or Edge. For `UNKNOWN_RESULT` during tab creation,
inspect the same task's owned tabs before retrying; do not create a second task
to guess whether the first operation succeeded.

PDF bytes come only from `POST /v2/tabs/{targetId}/download`, with `url`,
`timeoutMs` and `maxBytes`; cross-origin PDF hosts must already be confirmed.
Validate the complete returned bytes, length and SHA-256, then publication
identity/version before saving or importing. Do not implement a second CDP,
page-fetch/Base64 download or browser-startup path here. HTML, truncated files
and identity mismatches are not successful downloads.

## Access and verification ownership

The new access contract is `POST /v2/tabs/{targetId}/access`, returning sanitized
`state`, `failureCode`, `handoffRequired` and `interactionRequired`. This is a
contract for the runtime change, not a claim of completed integration or live
acceptance; check Broker capabilities before using it. A missing endpoint is an
environment/capability gap, not a subscription denial or permission to recreate
login logic in Python.

The Broker owns routine saved-account autofill and authorized login submission.
When the browser only offers its native account picker, the Broker falls back to
the user's own OS credential store entry (web-access `login-credential.ps1`);
`credentialStatus: not_configured` means the user must enrol once, not that the
institution lacks a subscription. The client sends `maxSteps: 6`, so the Broker
walks SAML/Shibboleth attribute-release consent and the password page in one
call. Follow the web-access federated login guide for consent decisions,
institutional entry and school selection. Python does not click login links or
select schools. After successful authentication, check the article once more.
On resume, reload a stale unauthorized article before looking for a PDF.
Hand visible verification controls, sliders and human challenges to the user
at `publisher_verification`. Never solve or bypass them. Stop on denial or
rate limits. Wait at most 30 seconds for a script transition.
After the permitted automatic login attempt, unresolved ordinary institutional
login also requires preserving and handing off the real login page, even when
`handoffRequired` is false. Do not complete or clear the session while waiting.
Actual SMS, dynamic-token, face or system-level verification requires handoff;
a tool restriction or unresolved capability gap must be reported separately.
While handed off, do not read or modify the page. After the user completes the
required step, `resume` re-observes the same task and verifies actual access;
the user's statement alone is not evidence of a valid PDF. After the 30-minute
control timeout, pages remain open. Check the old task first. If expiry or task
collection is confirmed, acquire the same article with a new session name in the
same Edge mode, preserving the original DOI, version and completed checks.
Never reclaim the released login tab. For delegated work, notify the parent
that user login is pending and let it resume the original child after a reply.

Preserve existing CLI statuses and add a specific failure code without replacing
them. Browser/control failure, site authentication or challenge, institutional
permission and file validation remain distinct. Bound retries for 401/403/429/418
and challenge pages; leave recovery to `web-access`, without copying credentials
or switching to a separate browser. This tool reuses legitimate access only and
does not grant subscriptions or bypass publisher access controls.

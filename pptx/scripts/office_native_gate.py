#!/usr/bin/env python3
"""Fail-closed native Microsoft Office acceptance gate.

The gate is deliberately separate from OfficeCLI.  OfficeCLI is useful for
static inspection and diagnostic previews, but only this module can produce
native-open/native-export evidence.  The Office skills share this gate's
baseline.  This PPTX copy adds PPTX-only preflight behavior while preserving
the shared behavior for other formats.
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Iterator, Sequence


STATUSES = {
    "PASS",
    "FAIL_OPEN",
    "FAIL_RENDER",
    "APP_UNAVAILABLE",
    "UNVERIFIED",
    "UNSAFE_PROCESS",
}

FORMAT_SPECS = {
    "pptx": {
        "extensions": {".pptx", ".potx"},
        "process": "POWERPNT.EXE",
        "progid": "PowerPoint.Application",
        "collection": "Presentations",
    },
    "docx": {
        "extensions": {".docx", ".dotx", ".dotm"},
        "process": "WINWORD.EXE",
        "progid": "Word.Application",
        "collection": "Documents",
    },
    "xlsx": {
        "extensions": {".xlsx", ".xlsm", ".xltx"},
        "process": "EXCEL.EXE",
        "progid": "Excel.Application",
        "collection": "Workbooks",
    },
}

APP_UNAVAILABLE_HRESULTS = {
    0x80040154,  # REGDB_E_CLASSNOTREG
    -2147221164,
    0x800401F3,  # CO_E_CLASSSTRING
    -2147221005,
}


class GateFailure(RuntimeError):
    """A failure with an explicit stage and release-facing status."""

    def __init__(
        self,
        status: str,
        phase: str,
        message: str,
        *,
        details: dict[str, Any] | None = None,
    ) -> None:
        if status not in STATUSES:
            raise ValueError(f"unknown native gate status: {status}")
        super().__init__(message)
        self.status = status
        self.phase = phase
        self.message = message
        self.details = details or {}


class ActivationFailure(RuntimeError):
    """COM activation failed before an Office document was opened."""


class OwnershipFailure(RuntimeError):
    """The task cannot prove exclusive ownership of an Office instance."""


class StageFailure(GateFailure):
    """A document open or native export failed."""


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest().upper()


def _exception_text(exc: BaseException) -> str:
    text = str(exc).strip()
    return f"{type(exc).__name__}: {text}" if text else type(exc).__name__


def _add_note(exc: BaseException, note: str) -> None:
    if hasattr(exc, "add_note"):
        exc.add_note(note)


def process_present(image_name: str) -> bool:
    """Check the exact Office image without touching COM."""

    creation_flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        result = subprocess.run(
            [
                "tasklist.exe",
                "/FI",
                f"IMAGENAME eq {image_name}",
                "/FO",
                "CSV",
                "/NH",
            ],
            capture_output=True,
            check=False,
            creationflags=creation_flags,
        )
    except OSError as exc:
        raise RuntimeError(f"unable to inspect {image_name}: {exc}") from exc
    if result.returncode != 0:
        stderr = (result.stderr or b"").decode("utf-8", errors="replace")
        raise RuntimeError(f"tasklist failed for {image_name}: {stderr.strip()}")
    stdout = result.stdout or b""
    if isinstance(stdout, str):
        stdout = stdout.encode("utf-8", errors="replace")
    wanted = image_name.lower().encode("ascii")
    for line in stdout.splitlines():
        first_field = line.strip().split(b",", 1)[0].strip(b'"').lower()
        if first_field == wanted:
            return True
    return False


def default_dispatch_ex(progid: str) -> Any:
    from win32com.client import DispatchEx

    return DispatchEx(progid)


def _require_unique_powerpoint_process(process: Any) -> None:
    result = subprocess.run(
        ["tasklist.exe", "/FI", "IMAGENAME eq POWERPNT.EXE", "/FO", "CSV", "/NH"],
        capture_output=True, check=False,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    if result.returncode != 0:
        raise OwnershipFailure("unable to enumerate PowerPoint processes")
    output = result.stdout or b""
    if isinstance(output, bytes):
        output = output.decode("utf-8", errors="replace")
    pids = [int(row[1]) for row in csv.reader(output.splitlines())
            if row and row[0].lower() == "powerpnt.exe"]
    if pids != [process.pid] or process.poll() is not None:
        raise OwnershipFailure("task-created PowerPoint is not the sole live PowerPoint process")


def _is_microsoft_office_binary(executable: Path) -> bool:
    import win32api

    translations = win32api.GetFileVersionInfo(str(executable), r"\VarFileInfo\Translation")
    companies = [
        win32api.GetFileVersionInfo(
            str(executable),
            rf"\StringFileInfo\{lang:04x}{page:04x}\CompanyName",
        )
        for lang, page in translations
    ]
    return "Microsoft Corporation" in companies


def _optional_str_attr(application: Any, name: str) -> str | None:
    try:
        value = getattr(application, name, None)
    except Exception:
        return None
    if isinstance(value, str):
        stripped = value.strip()
        return stripped or None
    return None


_NON_MICROSOFT_SERVER_MARKERS = ("wps", "kingsoft", "libreoffice", "openoffice")


def _verify_powerpoint_identity(
    application: Any,
    metadata: dict[str, Any],
    *,
    require_installed_binary: bool,
) -> None:
    """Refuse to treat WPS/Kingsoft or other third-party COM servers as PowerPoint."""

    app_name = _optional_str_attr(application, "Name")
    app_path = _optional_str_attr(application, "Path")
    if app_name:
        metadata["application_name"] = app_name
    if app_path:
        metadata["application_path"] = app_path

    name_lower = (app_name or "").lower()
    path_lower = (app_path or "").replace("\\", "/").lower()
    hijack_hint = (
        "Re-run with --powerpoint-exe pointing to a verified Microsoft POWERPNT.EXE."
    )
    if any(marker in name_lower for marker in _NON_MICROSOFT_SERVER_MARKERS) or any(
        marker in path_lower for marker in _NON_MICROSOFT_SERVER_MARKERS
    ):
        raise OwnershipFailure(
            "PowerPoint.Application resolved to a non-Microsoft Office server "
            f"(name={app_name!r}, path={app_path!r}); refusing to accept it as "
            f"Microsoft PowerPoint. {hijack_hint}"
        )
    if app_name and "microsoft" not in name_lower and "powerpoint" not in name_lower:
        raise OwnershipFailure(
            f"PowerPoint.Application resolved to unexpected server {app_name!r}; "
            f"cannot verify Microsoft PowerPoint identity. {hijack_hint}"
        )

    if require_installed_binary:
        if not app_path:
            raise OwnershipFailure(
                "PowerPoint.Application did not report application.Path; cannot verify "
                f"Microsoft PowerPoint identity. {hijack_hint}"
            )
        candidate = Path(app_path) / "POWERPNT.EXE"
        if not candidate.is_file():
            raise OwnershipFailure(
                f"PowerPoint.Application Path ({app_path}) does not contain POWERPNT.EXE "
                f"(possible third-party COM hijacking). {hijack_hint}"
            )
        try:
            is_microsoft = _is_microsoft_office_binary(candidate)
        except Exception as exc:
            raise OwnershipFailure(
                f"unable to verify Microsoft version metadata for {candidate}: "
                f"{_exception_text(exc)}. {hijack_hint}"
            ) from exc
        if not is_microsoft:
            raise OwnershipFailure(
                f"PowerPoint.Application executable ({candidate}) does not identify "
                f"Microsoft Office. {hijack_hint}"
            )
    elif app_path and Path(app_path).is_dir():
        candidate = Path(app_path) / "POWERPNT.EXE"
        if not candidate.is_file():
            raise OwnershipFailure(
                f"PowerPoint.Application Path ({app_path}) does not contain POWERPNT.EXE "
                f"(possible third-party COM hijacking). {hijack_hint}"
            )


def launch_microsoft_powerpoint(executable: Path) -> tuple[Any, Any]:
    """Explicitly launch Microsoft Office and bind its COM object to that PID."""
    from win32com.client import GetActiveObject

    executable = executable.resolve(strict=True)
    if executable.name.lower() != "powerpnt.exe":
        raise OwnershipFailure("expected an explicit POWERPNT.EXE path")
    if not _is_microsoft_office_binary(executable):
        raise OwnershipFailure("explicit executable does not identify Microsoft Office")
    if process_present("POWERPNT.EXE"):
        raise OwnershipFailure("PowerPoint appeared before explicit launch")
    startup = subprocess.STARTUPINFO()
    startup.dwFlags |= subprocess.STARTF_USESHOWWINDOW
    startup.wShowWindow = 0
    process = subprocess.Popen([str(executable), "/AUTOMATION"], startupinfo=startup,
                               creationflags=subprocess.CREATE_NO_WINDOW)
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        if process.poll() is not None:
            raise OwnershipFailure(f"task-created PowerPoint {process.pid} exited before binding")
        time.sleep(0.5)
        try:
            application = GetActiveObject("PowerPoint.Application")
        except Exception:
            continue
        if Path(application.Path).resolve() != executable.parent:
            del application
            continue
        # PowerPoint.Application has no HWND. Require the matching application
        # path and the original child to be the only live PowerPoint process.
        _require_unique_powerpoint_process(process)
        return application, process
    raise OwnershipFailure(f"task-created PowerPoint {process.pid} did not expose a verified object in time")


def default_com_runtime() -> Any:
    import pythoncom

    return pythoncom


def _is_app_unavailable(exc: BaseException) -> bool:
    hresult = getattr(exc, "hresult", None)
    if hresult in APP_UNAVAILABLE_HRESULTS:
        return True
    text = str(exc).lower()
    return any(
        marker in text
        for marker in (
            "class not registered",
            "invalid class string",
            "regdb_e_classnotreg",
            "co_e_classstring",
        )
    )


def _collection_count(application: Any, collection_name: str) -> int:
    try:
        collection = getattr(application, collection_name)
        return int(collection.Count)
    except Exception as exc:
        raise OwnershipFailure(
            f"unable to verify {collection_name}.Count; Office instance ownership is unknown"
        ) from exc


def _set_required(application: Any, name: str, value: Any) -> None:
    try:
        setattr(application, name, value)
    except Exception as exc:
        raise OwnershipFailure(
            f"unable to configure isolated Office instance property {name}"
        ) from exc


def _set_optional(application: Any, name: str, value: Any) -> None:
    try:
        setattr(application, name, value)
    except Exception:
        pass


def _require_hidden(application: Any) -> None:
    """Verify an Office application is hidden without changing its state."""

    try:
        visible = int(application.Visible)
    except Exception as exc:
        raise OwnershipFailure(
            "unable to verify isolated Office instance property Visible"
        ) from exc
    if visible != 0:
        raise OwnershipFailure("isolated Office instance is unexpectedly visible")


@dataclass
class OwnedApplication:
    application: Any
    collection_name: str
    created_by_task: bool = True
    exclusive_at_start: bool = False
    quit_performed: bool = False
    metadata: dict[str, Any] = field(default_factory=dict)
    process: Any = None
    identity_verified: bool = False
    operation_completed: bool = False


def _extract_hresult(error: BaseException) -> int | None:
    current: BaseException | None = error
    while current is not None:
        hresult = getattr(current, "hresult", None)
        if isinstance(hresult, int) and not isinstance(hresult, bool):
            return hresult
        if type(current).__name__ == "com_error" and current.args:
            code = current.args[0]
            if isinstance(code, int) and not isinstance(code, bool):
                return code
        current = current.__cause__
    return None


def _completed_process_self_exited(owner: OwnedApplication, error: BaseException) -> bool:
    if not (
        owner.operation_completed
        and owner.identity_verified
        and owner.process is not None
        and owner.collection_name == "Presentations"
    ):
        return False
    try:
        exit_code = owner.process.wait(timeout=3)
    except (subprocess.TimeoutExpired, OSError):
        return False
    if not isinstance(exit_code, int) or isinstance(exit_code, bool) or exit_code != 0:
        return False
    disconnect_hresult = _extract_hresult(error)
    owner.metadata["cleanup"] = "self_exited"
    owner.metadata["cleanup_exit_code"] = exit_code
    if disconnect_hresult is not None:
        owner.metadata["cleanup_hresult"] = disconnect_hresult
    else:
        owner.metadata["cleanup_reason"] = _exception_text(error.__cause__ or error)
    owner.created_by_task = False
    return True


def quit_owned_application(owner: OwnedApplication) -> None:
    """Quit only a task-created instance whose document collection is empty."""

    if not owner.created_by_task or not owner.exclusive_at_start:
        raise OwnershipFailure(
            "Office instance ownership is not proven; Application.Quit() is refused"
        )
    try:
        count = _collection_count(owner.application, owner.collection_name)
    except OwnershipFailure as exc:
        if _completed_process_self_exited(owner, exc):
            return
        raise
    if count != 0:
        raise OwnershipFailure(
            f"{owner.collection_name} still contains {count} document(s); Application.Quit() is refused"
        )
    try:
        owner.application.Quit()
    except Exception as exc:
        if _completed_process_self_exited(owner, exc):
            return
        raise OwnershipFailure("Application.Quit() failed; instance ownership is no longer safe") from exc
    owner.quit_performed = True
    owner.created_by_task = False
    owner.metadata["cleanup"] = "quit"


@contextmanager
def owned_application(
    spec: dict[str, Any],
    *,
    dispatch_ex: Callable[[str], Any] | None = None,
    com_runtime: Any | None = None,
    powerpoint_executable: Path | None = None,
    lifecycle_out: dict[str, Any] | None = None,
) -> Iterator[tuple[Any, OwnedApplication]]:
    """Create one isolated COM instance and fail closed on cleanup ambiguity."""

    runtime = com_runtime or default_com_runtime()
    dispatch = dispatch_ex or default_dispatch_ex
    runtime.CoInitialize()
    owner: OwnedApplication | None = None
    operation_error: BaseException | None = None
    try:
        try:
            if powerpoint_executable is not None:
                application, process = launch_microsoft_powerpoint(powerpoint_executable)
            else:
                application, process = dispatch(spec["progid"]), None
        except Exception as exc:
            raise ActivationFailure(_exception_text(exc)) from exc
        owner = OwnedApplication(application, spec["collection"], process=process,
                                 identity_verified=process is not None)
        if process is not None:
            owner.metadata.update({"launch": "explicit_microsoft_executable", "pid": process.pid,
                                   "application_path": str(application.Path), "version": str(application.Version)})
        initial_count = _collection_count(application, spec["collection"])
        if initial_count != 0:
            raise OwnershipFailure(
                f"new {spec['progid']} instance already has {initial_count} open document(s); "
                "exclusive ownership cannot be proven"
            )
        owner.exclusive_at_start = True

        if spec["progid"] == "PowerPoint.Application":
            if powerpoint_executable is None:
                _verify_powerpoint_identity(
                    application,
                    owner.metadata,
                    require_installed_binary=(dispatch_ex is None),
                )
            # A new PowerPoint DispatchEx instance is already hidden.  Native
            # PowerPoint rejects assigning Visible=False even in that state.
            _require_hidden(application)
        else:
            _set_required(application, "Visible", False)
        _set_optional(application, "DisplayAlerts", 0)
        _set_optional(application, "ScreenUpdating", False)
        if spec["progid"] == "Excel.Application":
            _set_optional(application, "AutomationSecurity", 3)
            _set_optional(application, "AskToUpdateLinks", False)
            _set_optional(application, "EnableEvents", False)
            _set_optional(application, "Calculation", -4135)  # xlCalculationManual
        yield application, owner
        owner.operation_completed = True
    except BaseException as exc:
        operation_error = exc
        raise
    finally:
        try:
            if owner is not None and owner.exclusive_at_start:
                try:
                    quit_owned_application(owner)
                except Exception as cleanup_error:
                    if operation_error is None:
                        raise
                    _add_note(operation_error, f"Office COM cleanup also failed: {_exception_text(cleanup_error)}")
        finally:
            if lifecycle_out is not None and owner is not None:
                lifecycle_out.clear()
                lifecycle_out.update(owner.metadata)
            try:
                runtime.CoUninitialize()
            except Exception as cleanup_error:
                if operation_error is None:
                    raise OwnershipFailure(f"COM uninitialization failed: {_exception_text(cleanup_error)}") from cleanup_error
                _add_note(operation_error, f"COM uninitialization also failed: {_exception_text(cleanup_error)}")


def _new_output(path: Path) -> Path:
    if path.exists():
        raise StageFailure(
            "FAIL_RENDER",
            "render",
            f"refusing to overwrite existing native export: {path}",
        )
    path.parent.mkdir(parents=True, exist_ok=True)
    return path


def _verify_files(directory: Path, pattern: str, expected: int) -> list[Path]:
    files = sorted(directory.glob(pattern))
    if len(files) != expected:
        raise StageFailure(
            "FAIL_RENDER",
            "render",
            f"native export produced {len(files)} file(s), expected {expected}",
            details={"pattern": pattern, "expected": expected, "actual": len(files)},
        )
    for path in files:
        try:
            size = path.stat().st_size
        except OSError as exc:
            raise StageFailure("FAIL_RENDER", "render", f"cannot inspect native export {path}: {exc}") from exc
        if size <= 0:
            raise StageFailure("FAIL_RENDER", "render", f"native export is empty: {path}")
    return files


def _open_pptx(application: Any, path: Path) -> tuple[Any, str]:
    presentations = application.Presentations
    open_no_repair = getattr(presentations, "Open2007", None)
    try:
        if callable(open_no_repair):
            # Open2007(FileName, ReadOnly=msoTrue, Untitled=msoFalse,
            #          WithWindow=msoFalse, OpenAndRepair=msoFalse)
            presentation = open_no_repair(str(path), -1, 0, 0, 0)
            open_method = "Open2007(OpenAndRepair=False)"
        else:
            presentation = presentations.Open(str(path), True, False, False)
            open_method = "Open"
    except Exception as exc:
        raise StageFailure("FAIL_OPEN", "open", f"PowerPoint could not open isolated copy: {_exception_text(exc)}") from exc
    if presentation is None:
        raise StageFailure("FAIL_OPEN", "open", "PowerPoint returned no presentation for isolated copy")
    return presentation, open_method


def _open_docx(application: Any, path: Path) -> Any:
    try:
        return application.Documents.Open(str(path), False, True, False)
    except Exception as exc:
        raise StageFailure("FAIL_OPEN", "open", f"Word could not open isolated copy: {_exception_text(exc)}") from exc


def _open_xlsx(application: Any, path: Path) -> Any:
    try:
        return application.Workbooks.Open(str(path), 0, True)
    except Exception as exc:
        raise StageFailure("FAIL_OPEN", "open", f"Excel could not open isolated copy: {_exception_text(exc)}") from exc


def _close_document(
    document: Any,
    *,
    save_changes: bool = False,
    close_without_arguments: bool = False,
) -> None:
    try:
        if close_without_arguments:
            document.Close()
        elif save_changes:
            document.Close(True)
        else:
            document.Close(False)
    except Exception as exc:
        raise GateFailure("UNVERIFIED", "cleanup", f"could not close isolated Office document: {_exception_text(exc)}") from exc


def parse_slide_selection(spec: str, slide_count: int | None = None) -> list[int]:
    """Parse a 1-based slide selection like "9" or "2,5-7" into sorted unique pages.

    Validates syntax and that every page is >= 1. When ``slide_count`` is given,
    also rejects pages above it; otherwise the upper bound is checked later once
    PowerPoint reports the real slide count.
    """
    selected: set[int] = set()
    tokens = [token.strip() for token in str(spec).split(",")]
    for token in tokens:
        if not token:
            raise ValueError(f"empty slide token in selection {spec!r}")
        if "-" in token:
            start_text, _, end_text = token.partition("-")
            try:
                start, end = int(start_text), int(end_text)
            except ValueError as exc:
                raise ValueError(f"invalid slide range {token!r}") from exc
            if start > end:
                raise ValueError(f"descending slide range {token!r}")
            page_iter = range(start, end + 1)
        else:
            try:
                page = int(token)
            except ValueError as exc:
                raise ValueError(f"invalid slide number {token!r}") from exc
            page_iter = range(page, page + 1)
        for page in page_iter:
            if page < 1:
                raise ValueError(f"slide {page} is not a positive page number")
            if slide_count is not None and page > slide_count:
                raise ValueError(f"slide {page} is outside 1..{slide_count}")
            selected.add(page)
    if not selected:
        raise ValueError(f"no slides selected from {spec!r}")
    return sorted(selected)


def _export_size(presentation: Any) -> tuple[int, int]:
    """PNG size that keeps the slide's aspect ratio, with the long edge at 1920 px."""
    try:
        width = float(presentation.PageSetup.SlideWidth)
        height = float(presentation.PageSetup.SlideHeight)
        scale = 1920 / max(width, height)
    except Exception as exc:
        raise StageFailure("FAIL_RENDER", "render", f"PowerPoint slide size could not be read: {_exception_text(exc)}") from exc
    return round(width * scale), round(height * scale)


def _render_pptx(
    presentation: Any,
    export_dir: Path,
    slide_count: int,
    slides: Sequence[int] | None = None,
) -> dict[str, Any]:
    indices = list(slides) if slides is not None else list(range(1, slide_count + 1))
    size = _export_size(presentation)
    for index in indices:
        output = _new_output(export_dir / f"slide-{index:04d}.png")
        try:
            presentation.Slides(index).Export(str(output), "PNG", *size)
        except Exception as exc:
            raise StageFailure(
                "FAIL_RENDER",
                "render",
                f"PowerPoint failed to export slide {index}: {_exception_text(exc)}",
                details={"slide": index},
            ) from exc
    files = _verify_files(export_dir, "slide-*.png", len(indices))
    result: dict[str, Any] = {"export": "native_png", "expected": len(indices), "files": len(files)}
    if slides is not None:
        result["slides"] = indices
    return result


def _resolve_pdftoppm() -> Path | None:
    user_profile = os.environ.get("USERPROFILE")
    if user_profile:
        candidate = Path(user_profile) / "poppler" / "poppler-24.08.0" / "Library" / "bin" / "pdftoppm.exe"
        if candidate.is_file():
            return candidate
    located = shutil.which("pdftoppm.exe")
    return Path(located).resolve() if located else None


def rasterize_pdf(pdf_path: Path, export_dir: Path, expected_pages: int) -> dict[str, Any]:
    executable = _resolve_pdftoppm()
    if executable is None:
        raise StageFailure(
            "FAIL_RENDER",
            "rasterize",
            "pdftoppm.exe was not found; Word PDF export cannot be accepted without rasterization",
        )
    prefix = _new_output(export_dir / "page-stem")
    try:
        result = subprocess.run(
            [str(executable), "-png", "-r", "144", str(pdf_path), str(prefix)],
            capture_output=True,
            check=False,
        )
    except OSError as exc:
        raise StageFailure("FAIL_RENDER", "rasterize", f"could not start pdftoppm.exe: {exc}") from exc
    if result.returncode != 0:
        stderr = (result.stderr or b"").decode("utf-8", errors="replace")
        raise StageFailure("FAIL_RENDER", "rasterize", f"pdftoppm.exe failed: {stderr.strip()}")
    files = _verify_files(export_dir, "page-stem-*.png", expected_pages)
    return {"rasterizer": str(executable), "expected": expected_pages, "files": len(files)}


def _export_pptx_pdf(presentation: Any, export_dir: Path) -> dict[str, Any]:
    pdf_path = _new_output(export_dir / "presentation-export.pdf")
    try:
        # ppSaveAsPDF = 32 (avoids pywin32 COM marshalling errors on ExportAsFixedFormat's optional PrintRange)
        presentation.SaveAs(str(pdf_path), 32)
    except Exception as exc:
        raise StageFailure(
            "FAIL_RENDER",
            "office_export",
            f"PowerPoint PDF export failed: {_exception_text(exc)}",
        ) from exc
    try:
        if not pdf_path.is_file():
            raise StageFailure("FAIL_RENDER", "office_export", "PowerPoint reported success but produced no PDF")
        size = pdf_path.stat().st_size
        if size <= 0:
            raise StageFailure("FAIL_RENDER", "office_export", "PowerPoint reported success but produced an empty PDF")
        with pdf_path.open("rb") as handle:
            header = handle.read(5)
        if header != b"%PDF-":
            raise StageFailure("FAIL_RENDER", "office_export", "PowerPoint PDF export does not start with %PDF-")
    except StageFailure:
        raise
    except OSError as exc:
        raise StageFailure("FAIL_RENDER", "office_export", f"cannot inspect PowerPoint PDF export: {exc}") from exc
    return {"export": "native_pdf", "bytes": size, "sha256": sha256(pdf_path)}


def _check_pptx(
    application: Any,
    isolated: Path,
    export_dir: Path,
    require_render: bool,
    render_slides: Sequence[int] | None = None,
    export_pdf: bool = False,
) -> dict[str, Any]:
    presentation, open_method = _open_pptx(application, isolated)
    primary_error: BaseException | None = None
    try:
        try:
            slide_count = int(presentation.Slides.Count)
        except Exception as exc:
            raise StageFailure("FAIL_OPEN", "open", f"PowerPoint slide collection could not be read: {_exception_text(exc)}") from exc
        if slide_count < 1:
            raise StageFailure("FAIL_OPEN", "open", "PowerPoint opened the file but reported no slides")
        result: dict[str, Any] = {
            "slides": slide_count,
            "native_open": True,
            "open_method": open_method,
        }
        if require_render:
            selected: Sequence[int] | None = render_slides
            if selected is not None:
                out_of_range = [p for p in selected if p > slide_count]
                if out_of_range:
                    raise StageFailure(
                        "FAIL_RENDER",
                        "render",
                        f"requested slides {out_of_range} exceed slide count {slide_count}",
                        details={"slides": list(selected), "slide_count": slide_count},
                    )
            result["native_render"] = _render_pptx(presentation, export_dir, slide_count, selected)
        if export_pdf:
            result["native_pdf"] = _export_pptx_pdf(presentation, export_dir)
        return result
    except BaseException as exc:
        primary_error = exc
        raise
    finally:
        try:
            _close_document(presentation, close_without_arguments=True)
        except BaseException as close_error:
            if primary_error is None:
                raise
            _add_note(primary_error, f"PowerPoint document cleanup also failed: {_exception_text(close_error)}")


def _check_docx(
    application: Any,
    isolated: Path,
    export_dir: Path,
    require_render: bool,
    rasterizer: Callable[[Path, Path, int], dict[str, Any]],
) -> dict[str, Any]:
    document = _open_docx(application, isolated)
    primary_error: BaseException | None = None
    try:
        try:
            repaginate = getattr(document, "Repaginate", None)
            if callable(repaginate):
                repaginate()
            page_count = int(document.ComputeStatistics(2))  # wdStatisticPages
        except Exception as exc:
            raise StageFailure("FAIL_OPEN", "open", f"Word page calculation failed: {_exception_text(exc)}") from exc
        if page_count < 1:
            raise StageFailure("FAIL_OPEN", "open", "Word opened the file but reported no pages")
        result: dict[str, Any] = {"pages": page_count, "native_open": True}
        if require_render:
            pdf_path = _new_output(export_dir / "word-export.pdf")
            try:
                document.ExportAsFixedFormat(str(pdf_path), 17)  # wdExportFormatPDF
            except Exception as exc:
                raise StageFailure("FAIL_RENDER", "office_export", f"Word PDF export failed: {_exception_text(exc)}") from exc
            try:
                if not pdf_path.is_file() or pdf_path.stat().st_size <= 0:
                    raise StageFailure("FAIL_RENDER", "office_export", "Word reported success but produced an empty PDF")
            except OSError as exc:
                raise StageFailure("FAIL_RENDER", "office_export", f"cannot inspect Word PDF export: {exc}") from exc
            office_export = {"format": "pdf", "bytes": pdf_path.stat().st_size}
            native_raster = rasterizer(pdf_path, export_dir, page_count)
            result["office_export"] = office_export
            result["rasterization"] = native_raster
        return result
    except BaseException as exc:
        primary_error = exc
        raise
    finally:
        try:
            _close_document(document)
        except BaseException as close_error:
            if primary_error is None:
                raise
            _add_note(primary_error, f"Word document cleanup also failed: {_exception_text(close_error)}")


def _check_xlsx(application: Any, isolated: Path, export_dir: Path, require_render: bool) -> dict[str, Any]:
    if require_render:
        raise GateFailure(
            "UNVERIFIED",
            "preflight",
            "XLSX native gate is open-only; --require-render is not supported",
        )
    workbook = _open_xlsx(application, isolated)
    primary_error: BaseException | None = None
    try:
        try:
            sheet_count = int(workbook.Worksheets.Count)
            workbook_count = int(application.Workbooks.Count)
        except Exception as exc:
            raise StageFailure("FAIL_OPEN", "open", f"Excel workbook structure could not be read: {_exception_text(exc)}") from exc
        if sheet_count < 1:
            raise StageFailure("FAIL_OPEN", "open", "Excel opened the file but reported no worksheets")
        return {
            "workbooks": workbook_count,
            "worksheets": sheet_count,
            "native_open": True,
            "native_render": False,
            "recalculation": False,
        }
    except BaseException as exc:
        primary_error = exc
        raise
    finally:
        try:
            _close_document(workbook)
        except BaseException as close_error:
            if primary_error is None:
                raise
            _add_note(primary_error, f"Excel workbook cleanup also failed: {_exception_text(close_error)}")


def _base_result(source: Path, format_name: str, before: str | None = None) -> dict[str, Any]:
    return {
        "ok": False,
        "status": "UNVERIFIED",
        "format": format_name,
        "file": str(source),
        "phase": "preflight",
        "source_sha256_before": before,
        "source_sha256_after": None,
        "details": {},
    }


def check_file(
    file_path: str | Path,
    format_name: str,
    *,
    allow_office_com: bool = False,
    require_render: bool = False,
    process_probe: Callable[[str], bool] | None = None,
    dispatch_ex: Callable[[str], Any] | None = None,
    com_runtime: Any | None = None,
    rasterizer: Callable[[Path, Path, int], dict[str, Any]] | None = None,
    powerpoint_executable: str | Path | None = None,
    render_output_dir: str | Path | None = None,
    render_slides: Sequence[int] | None = None,
    pdf_output: str | Path | None = None,
) -> dict[str, Any]:
    """Run a native gate; dependency injection keeps tests off real COM."""

    format_name = str(format_name).lower()
    source = Path(file_path).expanduser().resolve()
    result = _base_result(source, format_name)
    spec = FORMAT_SPECS.get(format_name)
    if spec is None:
        result["error"] = f"unsupported format: {format_name}"
        return result
    if not source.is_file():
        result["error"] = f"input file not found: {source}"
        return result
    try:
        before = sha256(source)
    except OSError as exc:
        result["error"] = f"cannot hash input: {_exception_text(exc)}"
        return result
    result["source_sha256_before"] = before
    retained_exports: Path | None = None
    if render_output_dir is not None:
        requested_exports = Path(render_output_dir).expanduser().absolute()
        retained_exports = requested_exports.resolve()
        if format_name != "pptx" or not require_render:
            result["error"] = "--render-output-dir requires PPTX --require-render"
        elif os.path.lexists(requested_exports) or retained_exports.exists():
            result["error"] = "render output directory already exists; choose a new directory"
        elif not retained_exports.parent.is_dir():
            result["error"] = "render output parent directory must already exist"
        if result.get("error"):
            result["source_sha256_after"] = before
            return result
    retained_pdf: Path | None = None
    if pdf_output is not None:
        requested_pdf = Path(pdf_output).expanduser().absolute()
        retained_pdf = requested_pdf.resolve()
        if format_name != "pptx":
            result["error"] = "--pdf-output is PPTX-only"
        elif requested_pdf.suffix.lower() != ".pdf":
            result["error"] = "--pdf-output path must end with .pdf"
        elif os.path.lexists(requested_pdf) or retained_pdf.exists():
            result["error"] = "PDF output path already exists; choose a new file path"
        elif not retained_pdf.parent.is_dir():
            result["error"] = "PDF output parent directory must already exist"
        if result.get("error"):
            result["source_sha256_after"] = before
            return result
    if source.suffix.lower() not in spec["extensions"]:
        result["error"] = f"--format {format_name} does not match input extension {source.suffix.lower()}"
        result["source_sha256_after"] = before
        return result
    if not allow_office_com:
        result["error"] = "native Office gate is disabled; pass --allow-office-com for this operation"
        result["source_sha256_after"] = before
        return result
    if format_name == "xlsx" and require_render:
        result["error"] = "XLSX native gate is open-only; --require-render is not supported"
        result["source_sha256_after"] = before
        return result

    if render_slides is not None and (format_name != "pptx" or not require_render):
        result["error"] = "--render-slides requires PPTX --require-render"
        result["source_sha256_after"] = before
        return result

    if powerpoint_executable is not None and (format_name != "pptx" or dispatch_ex is not None):
        result["error"] = "explicit PowerPoint executable is PPTX-only and cannot be combined with dispatch injection"
        result["source_sha256_after"] = before
        return result

    probe = process_probe or process_present
    try:
        if probe(spec["process"]):
            if format_name == "pptx":
                result["status"] = "UNVERIFIED"
                result["reason"] = "powerpoint_already_running"
                result["error"] = "请关闭 PowerPoint 后重试。"
            else:
                result["status"] = "UNSAFE_PROCESS"
                result["error"] = (
                    f"{spec['process']} is already running; refusing to start, "
                    "connect to, or close Office"
                )
            result["source_sha256_after"] = sha256(source)
            return result
    except Exception as exc:
        result["error"] = f"cannot prove that {spec['process']} is absent: {_exception_text(exc)}"
        result["source_sha256_after"] = sha256(source)
        return result

    workspace: Path | None = None
    _owner: OwnedApplication | None = None
    lifecycle: dict[str, Any] = {}
    try:
        workspace = Path(tempfile.mkdtemp(prefix="office-native-gate-"))
        isolated = workspace / source.name
        exports = workspace / "exports"
        if exports.exists():
            raise GateFailure("UNVERIFIED", "preflight", f"refusing to reuse existing native output directory: {exports}")
        exports.mkdir()
        shutil.copy2(source, isolated)
        after_copy = sha256(source)
        if after_copy != before or sha256(isolated) != before:
            raise GateFailure("UNVERIFIED", "preflight", "source changed while creating the isolated copy")

        with owned_application(
            spec,
            dispatch_ex=dispatch_ex,
            com_runtime=com_runtime,
            powerpoint_executable=Path(powerpoint_executable) if powerpoint_executable is not None else None,
            lifecycle_out=lifecycle,
        ) as (application, _owner):
            if format_name == "pptx":
                details = _check_pptx(
                    application,
                    isolated,
                    exports,
                    require_render,
                    render_slides,
                    export_pdf=(retained_pdf is not None),
                )
            elif format_name == "docx":
                details = _check_docx(application, isolated, exports, require_render, rasterizer or rasterize_pdf)
            else:
                details = _check_xlsx(application, isolated, exports, require_render)
            result["details"] = details
            result["phase"] = "cleanup"
        details["application_lifecycle"] = dict(_owner.metadata)
        result.update({
            "ok": True,
            "status": "PASS",
            "phase": "render" if (require_render or retained_pdf is not None) else "open",
            "details": details,
        })
    except ActivationFailure as exc:
        if _is_app_unavailable(exc.__cause__ or exc):
            result["status"] = "APP_UNAVAILABLE"
        result["phase"] = "activate"
        result["error"] = str(exc)
    except OwnershipFailure as exc:
        if result["phase"] != "cleanup":
            result["phase"] = "ownership"
        result["error"] = _exception_text(exc)
        if exc.__cause__ is not None:
            result["cause"] = _exception_text(exc.__cause__)
    except GateFailure as exc:
        result["status"] = exc.status
        result["phase"] = exc.phase
        result["error"] = exc.message
        result["details"].update(exc.details)
    except ModuleNotFoundError as exc:
        result["phase"] = "activate"
        result["error"] = f"native Office runtime is unavailable in this Python environment: {_exception_text(exc)}"
    except Exception as exc:
        result["phase"] = "activate"
        result["error"] = _exception_text(exc)
    finally:
        if _owner is not None:
            result["details"]["application_lifecycle"] = dict(_owner.metadata)
        elif lifecycle:
            result["details"]["application_lifecycle"] = dict(lifecycle)
        try:
            result["source_sha256_after"] = sha256(source)
        except OSError as exc:
            result["source_sha256_after"] = None
            result["status"] = "UNVERIFIED"
            result["phase"] = "integrity"
            result["error"] = f"cannot re-hash source after native gate: {_exception_text(exc)}"
        if result["source_sha256_after"] != before:
            result["ok"] = False
            result["status"] = "UNVERIFIED"
            result["phase"] = "integrity"
            result["error"] = "source SHA-256 changed during native gate; result is unverified"
        if result["ok"] and retained_exports is not None and workspace is not None:
            try:
                # Reserve a new directory after Office cleanup and source verification.
                # Exclusive file creation also protects concurrently added user files.
                retained_exports.mkdir(exist_ok=False)
                saved = []
                for rendered in sorted((workspace / "exports").glob("slide-*.png")):
                    target = retained_exports / rendered.name
                    with rendered.open("rb") as src, target.open("xb") as dst:
                        shutil.copyfileobj(src, dst)
                    if sha256(rendered) != sha256(target):
                        raise OSError(f"render copy verification failed: {target}")
                    saved.append({"path": str(target), "sha256": sha256(target)})
                if not saved:
                    raise OSError("no native slide images available to retain")
                result["details"]["native_render"]["retained_files"] = saved
            except OSError as exc:
                result.update(ok=False, status="FAIL_RENDER", phase="retain_render",
                              error=_exception_text(exc))
        if result["ok"] and retained_pdf is not None and workspace is not None:
            try:
                exported_pdf = workspace / "exports" / "presentation-export.pdf"
                if not exported_pdf.is_file():
                    raise OSError("no native PDF export available to retain")
                with exported_pdf.open("rb") as src, retained_pdf.open("xb") as dst:
                    shutil.copyfileobj(src, dst)
                retained_hash = sha256(retained_pdf)
                if sha256(exported_pdf) != retained_hash:
                    raise OSError(f"PDF copy verification failed: {retained_pdf}")
                result["details"]["native_pdf"]["path"] = str(retained_pdf)
                result["details"]["native_pdf"]["sha256"] = retained_hash
            except OSError as exc:
                result.update(ok=False, status="FAIL_RENDER", phase="retain_pdf",
                              error=_exception_text(exc))
        if workspace is not None:
            shutil.rmtree(workspace, ignore_errors=True)
    return result


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Fail-closed native Microsoft Office acceptance gate")
    subparsers = parser.add_subparsers(dest="operation", required=True)
    check = subparsers.add_parser("check", help="open an isolated Office copy and optionally export it")
    check.add_argument("file")
    check.add_argument("--format", required=True, choices=tuple(FORMAT_SPECS))
    check.add_argument("--json", action="store_true", help="emit one machine-readable JSON result")
    check.add_argument("--allow-office-com", action="store_true")
    check.add_argument("--require-render", action="store_true")
    check.add_argument("--render-output-dir", help="retain PPTX slide PNGs in a new directory")
    check.add_argument(
        "--render-slides",
        help='export only these 1-based PPTX slides, e.g. "9" or "2,5-7"; '
        "default exports every slide. Requires PPTX --require-render",
    )
    check.add_argument("--pdf-output", help="export PPTX natively to this new .pdf path via Microsoft PowerPoint")
    check.add_argument("--powerpoint-exe", help="explicit Microsoft POWERPNT.EXE for this PPTX check only")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    render_slides: list[int] | None = None
    if args.render_slides is not None:
        try:
            render_slides = parse_slide_selection(args.render_slides)
        except ValueError as exc:
            message = f"invalid --render-slides value: {exc}"
            if args.json:
                print(json.dumps({"status": "UNVERIFIED", "phase": "preflight", "error": message}, ensure_ascii=False, indent=2))
            else:
                print(f"UNVERIFIED [preflight]: {message}")
            return 2
    result = check_file(
        args.file,
        args.format,
        allow_office_com=args.allow_office_com,
        require_render=args.require_render,
        powerpoint_executable=args.powerpoint_exe,
        render_output_dir=args.render_output_dir,
        render_slides=render_slides,
        pdf_output=args.pdf_output,
    )
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    elif result.get("reason") == "powerpoint_already_running":
        print(result["error"])
    else:
        print(f"{result['status']} [{result['phase']}]: {result.get('error', 'native gate passed')}")
    return 0 if result["status"] == "PASS" else 2


if __name__ == "__main__":
    raise SystemExit(main())

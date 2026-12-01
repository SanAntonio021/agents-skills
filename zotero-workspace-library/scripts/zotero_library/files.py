"""PDF structural/hash checks shared by import, readback and conservative pruning."""
import hashlib
from pathlib import Path

from .errors import LibraryError


def file_hash(path):
    value = hashlib.sha256()
    try:
        with Path(path).open('rb') as stream:
            for chunk in iter(lambda: stream.read(1024 * 1024), b''):
                value.update(chunk)
    except OSError:
        raise LibraryError('attachment_file_unavailable') from None
    return value.hexdigest()


def _read_pages(stream, PdfReader, strict):
    stream.seek(0)
    reader = PdfReader(stream, strict=strict)
    if reader.is_encrypted and not reader.decrypt(''):
        raise LibraryError('pdf_unreadable')
    pages = len(reader.pages)
    if not pages:
        raise LibraryError('pdf_unreadable')
    annotated = any(bool(page.get('/Annots')) for page in reader.pages)
    return pages, annotated


def inspect_pdf(path, expected=None):
    try:
        from pypdf import PdfReader
    except ImportError:
        raise LibraryError('dependency_missing_pypdf') from None
    try:
        path = Path(path)
        if not path.is_file() or not 5 <= path.stat().st_size <= 200 * 1024 * 1024:
            raise LibraryError('pdf_unreadable')
        raw = path.read_bytes()
        sha = hashlib.sha256(raw).hexdigest()
        if expected is not None and expected != sha:
            raise LibraryError('pdf_hash_mismatch')
        if not raw.startswith(b'%PDF-'):
            raise LibraryError('not_pdf')
        # Keep every stream local; Zotero receives no Python-held file handle.
        with path.open('rb') as stream:
            try:
                pages, annotated = _read_pages(stream, PdfReader, strict=True)
            except LibraryError:
                raise
            except Exception:
                pages, annotated = _read_pages(stream, PdfReader, strict=False)
        return {'sha256': sha, 'pages': pages, 'embedded_annotations': annotated}
    except LibraryError:
        raise
    except Exception:
        raise LibraryError('pdf_inspection_unknown') from None

"""Filesystem safety helpers: atomic writes, identifier and filename validation."""

from __future__ import annotations

import os
import re
import uuid
from pathlib import Path

_INVALID_ID_RE = re.compile(r'[<>:"/\\|?*\x00-\x1f]')


def atomic_write_text(path: Path, content: str, encoding: str = "utf-8") -> Path:
    """Writes text atomically via a same-directory temp file and os.replace."""
    target = Path(path).resolve()
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = target.with_name(f".{target.name}.{uuid.uuid4().hex[:8]}.tmp")
    try:
        tmp_path.write_text(content, encoding=encoding)
        os.replace(tmp_path, target)
    except Exception:
        if tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass
        raise
    return target


def validate_safe_id(value: str, field_name: str = "id") -> str:
    """Rejects empty, path-traversal, or Windows-illegal identifier names."""
    cleaned = value.strip()
    if not cleaned:
        raise ValueError(f"{field_name} cannot be empty.")
    if cleaned in (".", "..") or ".." in cleaned:
        raise ValueError(f"{field_name} cannot contain '..': {value!r}")
    if _INVALID_ID_RE.search(cleaned):
        raise ValueError(f"{field_name} contains invalid path characters: {value!r}")
    return cleaned


def validate_safe_filename(filename: str, field_name: str = "filename") -> str:
    """Ensures a filename is a bare file name without directory separators or drive letters."""
    cleaned = filename.strip()
    if not cleaned:
        raise ValueError(f"{field_name} cannot be empty.")
    if "/" in cleaned or "\\" in cleaned or ":" in cleaned:
        raise ValueError(f"{field_name} must be a bare file name without path separators: {filename!r}")
    if cleaned in (".", "..") or ".." in cleaned:
        raise ValueError(f"{field_name} cannot contain '..': {filename!r}")
    if _INVALID_ID_RE.search(cleaned):
        raise ValueError(f"{field_name} contains invalid characters: {filename!r}")
    return cleaned

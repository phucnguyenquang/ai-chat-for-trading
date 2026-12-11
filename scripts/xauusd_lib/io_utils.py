"""Portable atomic write-once snapshot persistence and JSON helpers."""

from __future__ import annotations

import errno
import json
import os
import tempfile
from pathlib import Path
from typing import Any

from .errors import HelperError


def publish(path: Path, obj: Any) -> None:
    """Write an immutable snapshot atomically, refusing to overwrite existing files."""
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        raise HelperError(
            f"snapshot already exists: {path}",
            code="SNAPSHOT_EXISTS",
            path=str(path),
        )
    payload = json.dumps(obj, allow_nan=False)
    with tempfile.NamedTemporaryFile(
        dir=path.parent, delete=False, mode="w", encoding="utf-8"
    ) as f:
        tmp_name = f.name
        try:
            f.write(payload)
            f.flush()
            os.fsync(f.fileno())
        except Exception:
            os.unlink(tmp_name)
            raise

    try:
        try:
            os.link(tmp_name, path)
        except OSError as exc:
            if exc.errno == errno.EEXIST:
                raise HelperError(
                    f"snapshot already exists: {path}",
                    code="SNAPSHOT_EXISTS",
                    path=str(path),
                ) from exc
            if exc.errno in (errno.EXDEV, errno.EPERM, errno.ENOTSUP, errno.EACCES):
                # Fallback for filesystems without hardlinks (e.g., exFAT/SMB/Windows).
                fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
                try:
                    os.write(fd, payload.encode("utf-8"))
                finally:
                    os.close(fd)
            else:
                raise
    finally:
        if os.path.exists(tmp_name):
            os.unlink(tmp_name)


def write_atomic(path: Path, obj: Any) -> None:
    """Atomically write/replace a non-snapshot output file (e.g. ingest output or ledger)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(obj, allow_nan=False, separators=(",", ":"))
    with tempfile.NamedTemporaryFile(
        dir=path.parent, delete=False, mode="w", encoding="utf-8"
    ) as f:
        tmp_name = f.name
        try:
            f.write(payload)
            f.flush()
            os.fsync(f.fileno())
        except Exception:
            os.unlink(tmp_name)
            raise
    os.replace(tmp_name, path)

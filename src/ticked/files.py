# SPDX-FileCopyrightText: 2026 The Ticked contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""Safe local copies of attachments: names come from the server and must never choose where we write."""

from __future__ import annotations

import hashlib
import os
from pathlib import Path


class UnsafePath(ValueError):
    pass


def attachment_path(base: Path, attachment_id: str, name: str) -> Path:
    """``base/<sha256(id)[:16]>/<file name only>``; refuses anything that would land outside ``base``."""
    safe_name = Path(name.replace("\\", "/")).name.strip() or "file"
    if safe_name in (".", ".."):
        safe_name = "file"
    folder = hashlib.sha256(attachment_id.encode()).hexdigest()[:16]
    target = base / folder / safe_name
    if not target.resolve().is_relative_to(base.resolve()):
        raise UnsafePath(name)
    return target


def write_private(path: Path, data: bytes) -> None:
    """Write ``data`` readable by the user only (folders 0700, file 0600)."""
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    os.chmod(path.parent, 0o700)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "wb") as handle:
        handle.write(data)

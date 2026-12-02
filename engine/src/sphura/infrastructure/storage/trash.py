"""Recoverable delete: the Windows Recycle Bin (shell API via ctypes, no new dependency).

Elsewhere (Linux and macOS, used in development) files go to the freedesktop trash
folder so nothing is ever destroyed outright by SPHURA's cleanup."""

from __future__ import annotations

import ctypes
import os
import shutil
import sys
import time
from pathlib import Path

_FO_DELETE = 0x0003
# Undo-able (Recycle Bin), no "are you sure" and no progress dialog. FOF_WANTNUKEWARNING keeps
# Windows asking before it would destroy a file the Recycle Bin can't hold (too big, no bin).
_FLAGS = 0x0040 | 0x0010 | 0x0004 | 0x0400 | 0x4000
_IN_USE = {0x20, 0x21, 0x78, 0x7C, 0x91}  # sharing / lock violations and "in use" codes


class TrashError(Exception):
    pass


def send_to_trash(path: str) -> None:
    """Move one file to the Recycle Bin; raises TrashError with a plain reason."""
    if sys.platform == "win32":
        _windows(path)
    else:
        _freedesktop(Path(path))


def _windows(path: str) -> None:
    from ctypes import wintypes

    class SHFILEOPSTRUCTW(ctypes.Structure):
        _fields_ = [
            ("hwnd", wintypes.HWND), ("wFunc", wintypes.UINT), ("pFrom", wintypes.LPCWSTR),
            ("pTo", wintypes.LPCWSTR), ("fFlags", ctypes.c_uint16),
            ("fAnyOperationsAborted", wintypes.BOOL),
            ("hNameMappings", ctypes.c_void_p), ("lpszProgressTitle", wintypes.LPCWSTR),
        ]  # fmt: skip

    op = SHFILEOPSTRUCTW(
        None, _FO_DELETE, os.path.abspath(path) + "\0", None, _FLAGS, False, None, None
    )
    code = ctypes.windll.shell32.SHFileOperationW(ctypes.byref(op))  # type: ignore[attr-defined]
    if op.fAnyOperationsAborted:
        raise TrashError("kept: you chose not to delete it permanently")
    if code:
        raise TrashError(
            "in use by another program" if code in _IN_USE else f"Windows refused (code {code:#x})"
        )
    if os.path.exists(path):
        raise TrashError("still there after the delete; it may be in use")


def _freedesktop(p: Path) -> None:
    base = Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local" / "share") / "Trash"
    (base / "files").mkdir(parents=True, exist_ok=True)
    (base / "info").mkdir(parents=True, exist_ok=True)
    name, n = p.name, 1
    while (base / "files" / name).exists():
        name, n = f"{p.stem}.{n}{p.suffix}", n + 1
    stamp = time.strftime("%Y-%m-%dT%H:%M:%S")
    (base / "info" / f"{name}.trashinfo").write_text(
        f"[Trash Info]\nPath={p.resolve()}\nDeletionDate={stamp}\n", encoding="utf-8"
    )
    try:
        shutil.move(str(p), str(base / "files" / name))
    except OSError as e:
        raise TrashError(e.strerror or str(e)) from e

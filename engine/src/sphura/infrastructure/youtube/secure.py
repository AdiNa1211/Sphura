"""Secrets at rest: Windows DPAPI (tied to the signed-in Windows user), elsewhere a file
only the user can read. Used for the YouTube OAuth client and tokens."""

from __future__ import annotations

import contextlib
import ctypes
import os
import sys
from ctypes import wintypes
from pathlib import Path

ENTROPY = b"SPHURA youtube publish"


class _Blob(ctypes.Structure):
    _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char))]


def _blob(data: bytes) -> tuple[_Blob, ctypes.Array[ctypes.c_char]]:
    # The buffer is returned too: the struct only points at it, so it must stay alive
    buf = ctypes.create_string_buffer(data, len(data))
    return _Blob(len(data), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char))), buf


def _dpapi(data: bytes, protect: bool) -> bytes:
    crypt32 = ctypes.windll.crypt32  # type: ignore[attr-defined]
    kernel32 = ctypes.windll.kernel32  # type: ignore[attr-defined]
    (src, _keep1), (ent, _keep2), out = _blob(data), _blob(ENTROPY), _Blob()
    fn = crypt32.CryptProtectData if protect else crypt32.CryptUnprotectData
    ok = fn(ctypes.byref(src), None, ctypes.byref(ent), None, None, 0x1, ctypes.byref(out))
    if not ok:
        raise OSError("Windows couldn't protect or read the saved YouTube sign-in")
    try:
        return ctypes.string_at(out.pbData, out.cbData)
    finally:
        kernel32.LocalFree(out.pbData)


def write_secret(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    blob = _dpapi(data, True) if sys.platform == "win32" else data
    tmp = path.with_suffix(".tmp")
    tmp.write_bytes(blob)
    with contextlib.suppress(OSError):
        os.chmod(tmp, 0o600)
    os.replace(tmp, path)


def read_secret(path: Path) -> bytes | None:
    try:
        blob = path.read_bytes()
    except OSError:
        return None
    return _dpapi(blob, False) if sys.platform == "win32" else blob


def delete_secret(path: Path) -> None:
    with contextlib.suppress(OSError):
        path.unlink()

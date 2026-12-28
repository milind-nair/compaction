"""Per-session state on disk, safe against hooks running at the same time."""

from __future__ import annotations

import os
import re
import secrets
import time
from contextlib import contextmanager
from pathlib import Path

from ..ledger import write_text


def data_dir() -> Path:
    root = os.environ.get("COMPACTION_GUARD_DATA") or os.environ.get("CLAUDE_PLUGIN_DATA")
    return Path(root) if root else Path.home() / ".compaction-guard"


def long_path(path) -> str:
    """``path`` in a form Windows can open past its 260-character limit."""
    text = str(path)
    if os.name != "nt" or not text or text.startswith("\\\\?\\"):
        return text
    full = os.path.abspath(text)
    if len(full) < 240:  # a directory is limited to 248
        return text
    return "\\\\?\\" + ("UNC\\" + full[2:] if full.startswith("\\\\") else full)


def process_alive(pid: int) -> bool:
    """False only when there is certainly no such process."""
    if os.name == "nt":  # os.kill(pid, 0) would terminate the process here
        import ctypes
        from ctypes import wintypes

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.OpenProcess.restype = wintypes.HANDLE
        kernel32.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
        kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
        handle = kernel32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
        if not handle:
            return ctypes.get_last_error() != 87  # ERROR_INVALID_PARAMETER: no such process
        code = wintypes.DWORD()
        answered = kernel32.GetExitCodeProcess(handle, ctypes.byref(code))
        kernel32.CloseHandle(handle)
        return not answered or code.value == 259  # STILL_ACTIVE
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except (OSError, OverflowError):
        return True
    return True


@contextmanager
def file_lock(path: Path, wait: float, stale: float = 180.0):
    """Exclusive-create lock file; works the same on Windows, macOS and Linux.

    Yields False instead of raising when the lock cannot be had within ``wait``
    seconds. A lock left by a killed hook is taken over at once when its process
    is gone, and otherwise after ``stale`` seconds.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    deadline = time.monotonic() + wait
    owner = f"{os.getpid()} {secrets.token_hex(8)}"
    held = False
    while not held:
        try:
            handle = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            try:
                os.write(handle, owner.encode())
            finally:
                os.close(handle)
            held = True
            break
        except FileExistsError:
            try:
                holder = path.read_text(encoding="utf-8")
                pid = (holder.split() or [""])[0]
                gone = pid.isdigit() and int(pid) > 0 and not process_alive(int(pid))
                if gone or time.time() - path.stat().st_mtime > stale:
                    if path.read_text(encoding="utf-8") == holder:  # not already taken over
                        path.unlink()
                        continue
            except (OSError, ValueError):
                pass
        except OSError:  # Windows reports a file being deleted as access denied
            pass
        if time.monotonic() >= deadline:
            break
        time.sleep(0.1)
    if not held:
        log(f"could not get the lock {path.parent.name}/{path.name}")
    try:
        yield held
    finally:
        if held:
            _release(path, owner)


def _release(path: Path, owner: str) -> None:
    """Remove the lock if it is still ours."""
    for _ in range(20):
        try:
            if path.read_text(encoding="utf-8") == owner:
                path.unlink()
            return
        except PermissionError:  # Windows, while a waiter is reading it
            time.sleep(0.05)
        except (OSError, ValueError):
            return


class Session:
    def __init__(self, session_id: str, root: Path | None = None) -> None:
        safe = re.sub(r"[^A-Za-z0-9_-]", "-", session_id or "unknown")[:128]
        self.dir = (root or data_dir()) / "sessions" / safe
        self.precompact_path = self.dir / "precompact"  # transcript size when compaction began
        self.compacted_path = self.dir / "compacted.txt"  # hooks.json starts Python on a prompt only if this exists
        self.settings_path = self.dir / "settings.json"

    def lock(self, wait: float = 5.0):
        return file_lock(self.dir / "recall.lock", wait)

    def precompact_size(self) -> int | None:
        try:
            return int(self.precompact_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None

    def set_compacted(self, on: bool) -> None:
        if on:
            write_text(self.compacted_path, "1")
        else:
            try:
                self.compacted_path.unlink()
            except FileNotFoundError:
                pass


def log(message: str) -> None:
    """Append to errors.log, keeping the file small. Never raises."""
    try:
        path = data_dir() / "errors.log"
        path.parent.mkdir(parents=True, exist_ok=True)
        if path.exists() and path.stat().st_size > 200_000:
            os.replace(path, path.with_suffix(".log.old"))
        with open(path, "a", encoding="utf-8") as handle:
            handle.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} {message}\n")
    except OSError:
        pass

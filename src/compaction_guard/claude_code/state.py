"""Per-session state on disk, safe against hooks running at the same time."""

from __future__ import annotations

import json
import os
import re
import time
from contextlib import contextmanager
from pathlib import Path

from ..ledger import Ledger, write_json


def data_dir() -> Path:
    root = os.environ.get("COMPACTION_GUARD_DATA") or os.environ.get("CLAUDE_PLUGIN_DATA")
    return Path(root) if root else Path.home() / ".compaction-guard"


@contextmanager
def file_lock(path: Path, wait: float, stale: float = 180.0):
    """Exclusive-create lock file; works the same on Windows, macOS and Linux.

    Yields False instead of raising when the lock cannot be had within ``wait``
    seconds. A lock older than ``stale`` seconds was left by a killed hook.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    deadline = time.monotonic() + wait
    held = False
    while not held:
        try:
            os.close(os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY))
            held = True
            break
        except FileExistsError:
            try:
                if time.time() - path.stat().st_mtime > stale:
                    path.unlink()
                    continue
            except OSError:
                pass
        except OSError:  # Windows reports a file being deleted as access denied
            pass
        if time.monotonic() >= deadline:
            break
        time.sleep(0.1)
    try:
        yield held
    finally:
        if held:
            try:
                path.unlink()
            except OSError:
                pass


class Session:
    def __init__(self, session_id: str, root: Path | None = None) -> None:
        safe = re.sub(r"[^A-Za-z0-9_-]", "-", session_id or "unknown")[:128]
        self.dir = (root or data_dir()) / "sessions" / safe
        self.ledger_path = self.dir / "ledger.json"
        self.state_path = self.dir / "state.json"
        self.pending_path = self.dir / "pending-repair.txt"
        self.notice_path = self.dir / "pending-notice.txt"
        self.report_path = self.dir / "reports.json"

    def ledger(self) -> Ledger:
        return Ledger.load(self.ledger_path)

    def state(self) -> dict:
        return _read_json(self.state_path, {})

    def save_state(self, state: dict) -> None:
        write_json(self.state_path, state)

    def lock(self, wait: float):
        return file_lock(self.dir / "ledger.lock", wait)

    def reports(self) -> list:
        return _read_json(self.report_path, [])

    def add_report(self, report: dict) -> None:
        write_json(self.report_path, (self.reports() + [report])[-50:])

    def set_pending(self, text: str) -> None:
        """Replace any undelivered repair; a newer compaction re-checks every item."""
        self._put(self.pending_path, text)

    def set_notice(self, text: str) -> None:
        """A message for the user; empty drops an undelivered one."""
        self._put(self.notice_path, text)

    def take_pending(self) -> str:
        return self._take(self.pending_path)

    def take_notice(self) -> str:
        return self._take(self.notice_path)

    # hooks.json starts Python only when a pending-*.txt file exists, so temporary
    # and claimed files must not match that pattern.
    def _put(self, path: Path, text: str) -> None:
        if not text:
            try:
                path.unlink()
            except FileNotFoundError:
                pass
            return
        self.dir.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(text, encoding="utf-8")
        os.replace(tmp, path)

    def _take(self, path: Path) -> str:
        """Claim a pending file. The rename is atomic, so only one hook delivers it."""
        claimed = self.dir / f"{path.stem}.{os.getpid()}.claimed"
        try:
            os.replace(path, claimed)
        except OSError:
            return ""
        text = claimed.read_text(encoding="utf-8")
        claimed.unlink()
        return text


def _read_json(path: Path, default):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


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

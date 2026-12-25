import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Optional

from services.config import BASE_DIR
from services.errors import AppError
from services.itunes.worker import BUSY_MESSAGE, PROG_ID
from services.music_sync.player import EXPORT_TIMEOUT_S

BLOCKING_APPS = ("AppleInc.AppleMusic*", "AppleInc.AppleDevices*")


def _is_installed() -> bool:
    try:
        import pywintypes
    except ImportError:
        return False
    try:
        pywintypes.IID(PROG_ID)
    except pywintypes.com_error:
        return False
    return True


def _has_newer_apps() -> bool:
    packages = Path(os.environ.get("LOCALAPPDATA", "")) / "Packages"
    return any(next(packages.glob(pattern), None) is not None for pattern in BLOCKING_APPS)


class ITunesPlayer:
    key = "itunes"
    name = "iTunes"
    requirement = "iTunes sync needs Windows with iTunes installed"
    syncs_favorites = False
    syncs_playlist_details = False

    def is_available(self) -> bool:
        return sys.platform == "win32" and _is_installed()

    def problem(self) -> Optional[str]:
        if sys.platform != "win32":
            return None
        if not _is_installed():
            return "Install iTunes to sync your iPhone"
        if _has_newer_apps():
            return "iTunes can't sync your iPhone until you uninstall Apple Music and Apple Devices"
        return None

    def default_folder(self) -> Optional[str]:
        return self.run("media_folder") or None

    def run(self, command: str, *args: str, timeout: float = EXPORT_TIMEOUT_S) -> str:
        if not self.is_available():
            raise AppError(501, self.requirement)
        try:
            result = subprocess.run(
                [sys.executable, "-m", "services.itunes.worker"],
                input=json.dumps({"command": command, "args": args}),
                capture_output=True,
                encoding="utf-8",
                timeout=timeout,
                cwd=BASE_DIR,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        except subprocess.TimeoutExpired as exc:
            raise AppError(504, f"iTunes took too long to respond. {BUSY_MESSAGE}") from exc
        except OSError as exc:
            raise AppError(502, "Couldn't start the iTunes helper") from exc
        if result.returncode != 0:
            raise AppError(502, result.stderr.strip() or "iTunes returned an error")
        return result.stdout

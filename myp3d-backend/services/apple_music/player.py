import subprocess
import sys
from typing import Optional

from services.config import BASE_DIR
from services.errors import AppError
from services.music_sync.player import EXPORT_TIMEOUT_S

SCRIPTS_DIR = BASE_DIR / "applescripts"
NOT_AUTHORIZED_CODE = "-1743"


class AppleMusicPlayer:
    key = "apple"
    name = "Apple Music"
    requirement = "Apple Music sync needs macOS"
    syncs_favorites = True
    syncs_playlist_details = True

    def is_available(self) -> bool:
        return sys.platform == "darwin"

    def problem(self) -> Optional[str]:
        return None

    def default_folder(self) -> Optional[str]:
        return None

    def run(self, command: str, *args: str, timeout: float = EXPORT_TIMEOUT_S) -> str:
        if not self.is_available():
            raise AppError(501, self.requirement)
        try:
            result = subprocess.run(
                ["osascript", str(SCRIPTS_DIR / f"{command}.applescript"), *args],
                capture_output=True,
                text=True,
                encoding="utf-8",
                timeout=timeout,
            )
        except subprocess.TimeoutExpired as exc:
            raise AppError(504, "Music took too long to respond") from exc
        except OSError as exc:
            raise AppError(502, "Couldn't run osascript") from exc
        if result.returncode != 0:
            stderr = result.stderr.strip()
            if NOT_AUTHORIZED_CODE in stderr:
                raise AppError(
                    403,
                    "Allow myp3d to control Music in System Settings → Privacy & Security → Automation",
                )
            raise AppError(502, stderr or "Music returned an error")
        return result.stdout.rstrip("\n")

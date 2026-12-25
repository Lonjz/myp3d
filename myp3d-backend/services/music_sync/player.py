from typing import Optional, Protocol

FIELD_SEP = "\x1f"
RECORD_SEP = "\x1e"
GROUP_SEP = "\x1d"
EXPORT_TIMEOUT_S = 300.0
TRACK_TIMEOUT_S = 60.0


class MusicPlayer(Protocol):
    key: str
    name: str
    requirement: str
    syncs_favorites: bool
    syncs_playlist_details: bool

    def is_available(self) -> bool: ...

    def problem(self) -> Optional[str]: ...

    def default_folder(self) -> Optional[str]: ...

    def run(self, command: str, *args: str, timeout: float = EXPORT_TIMEOUT_S) -> str: ...

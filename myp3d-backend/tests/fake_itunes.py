import shutil
from itertools import count
from pathlib import Path
from typing import Any, Optional

from services.errors import AppError
from services.itunes import worker
from tests import seed


class Collection:
    def __init__(self, app: "FakeITunes", items: list[Any]) -> None:
        self._app = app
        self._items = items

    @property
    def Count(self) -> int:
        return len(self._items)

    def Item(self, index: int) -> Any:
        return self._items[index - 1]

    def ItemByPlayOrder(self, index: int) -> Any:
        return self._items[index - 1]

    def ItemByPersistentID(self, high: int, low: int) -> Any:
        assert -(1 << 31) <= high < 1 << 31 and -(1 << 31) <= low < 1 << 31
        return next((item for item in self._items if self._app.halves(item) == (high, low)), None)


class Artwork:
    def __init__(self, track: "Track") -> None:
        self._track = track

    @property
    def Count(self) -> int:
        return 1 if self._track.art else 0

    def Item(self, _index: int) -> "Artwork":
        return self

    def SetArtworkFromFile(self, path: str) -> None:
        self._track.AddArtworkFromFile(path)


class Track:
    Kind = worker.TRACK_KIND_FILE
    RatingKind = worker.RATING_KIND_USER

    def __init__(self, app: "FakeITunes", path: Path) -> None:
        tags = seed.read_tags(path)
        self._app = app
        self.key = next(app.keys)
        self.Name, self.Artist, self.Album = (tags[name] or "" for name in ("title", "artist", "album"))
        self.AlbumArtist = ""
        self.Location = str(path)
        self.PlayedCount = 0
        self.Rating = 0
        self.art = tags["has_cover"]
        self.Artwork = Artwork(self)

    def AddArtworkFromFile(self, path: str) -> None:
        seed.write_tags(Path(self.Location), self.Name, self.Artist, self.Album, Path(path).read_bytes())
        self.art = True

    def Delete(self) -> None:
        self._app.tracks.remove(self)
        for playlist in self._app.playlists:
            playlist.entries[:] = [entry for entry in playlist.entries if entry.track is not self]


class Entry:
    def __init__(self, playlist: "Playlist", track: Track) -> None:
        self._playlist = playlist
        self.track = track
        self.key = track.key

    def Delete(self) -> None:
        if self._playlist.app.deletes_from_library:
            self.track.Delete()
            return
        self._playlist.entries.remove(self)


class Playlist:
    Kind = worker.PLAYLIST_KIND_USER
    Smart = False
    SpecialKind = worker.SPECIAL_KIND_NONE
    Shuffle = False

    def __init__(self, app: "FakeITunes", name: str) -> None:
        self.app = app
        self.key = next(app.keys)
        self.Name = name
        self.newest_first = False
        self.entries: list[Entry] = []

    @property
    def Tracks(self) -> Collection:
        return Collection(self.app, self.entries)

    def AddTrack(self, track: Track) -> None:
        if any(entry.track is track for entry in self.entries):
            return
        self.entries.insert(0 if self.newest_first else len(self.entries), Entry(self, track))

    def Delete(self) -> None:
        self.app.playlists.remove(self)

    def names(self) -> list[str]:
        return [entry.track.Name for entry in self.entries]

    def show(self, *names: str) -> None:
        self.entries.sort(key=lambda entry: names.index(entry.track.Name))


class Status:
    InProgress = False

    def __init__(self, tracks: Collection) -> None:
        self.Tracks = tracks


class FakeITunes:
    def __init__(self, home: Path) -> None:
        self.keys = (0xFEDCBA9800000000 + number for number in count(0xF0000001))
        self.home = home
        self.media: Optional[Path] = None
        self.deletes_from_library = False
        self.tracks: list[Track] = []
        self.playlists: list[Playlist] = []
        self.commands: list[str] = []
        self.LibraryPlaylist = self
        self.LibrarySource = self
        self.LibraryXMLPath = str(home / "iTunes Library.xml")

    @property
    def Tracks(self) -> Collection:
        return Collection(self, self.tracks)

    @property
    def Playlists(self) -> Collection:
        return Collection(self, self.playlists)

    def halves(self, item: Any) -> tuple[int, int]:
        high, low = item.key >> 32, item.key & 0xFFFFFFFF
        return tuple(half - (1 << 32) if half >= 1 << 31 else half for half in (high, low))

    def ITObjectPersistentIDHigh(self, item: Any) -> int:
        return self.halves(item)[0]

    def ITObjectPersistentIDLow(self, item: Any) -> int:
        return self.halves(item)[1]

    def AddFile(self, path: str) -> Status:
        source = Path(path)
        if self.media is not None and self.media not in source.parents:
            copy = self.media / source.name
            copy.parent.mkdir(parents=True, exist_ok=True)
            source = Path(shutil.copyfile(source, copy))
        track = Track(self, source)
        self.tracks.append(track)
        return Status(Collection(self, [track]))

    def CreatePlaylist(self, name: str) -> Playlist:
        playlist = Playlist(self, name)
        self.playlists.append(playlist)
        return playlist

    def playlist(self, name: str) -> Playlist:
        return next(playlist for playlist in self.playlists if playlist.Name == name)

    def track(self, name: str) -> Track:
        return next(track for track in self.tracks if track.Name == name)

    def run(self, command: str, *args: str, timeout: float = 0) -> str:
        self.commands.append(command)
        try:
            return worker.COMMANDS[command](self, *args)
        except worker.WorkerError as exc:
            raise AppError(502, str(exc)) from exc

import json
import sys
import time
from pathlib import Path
from typing import Any, Iterator, Optional

from services.music_sync.player import FIELD_SEP, GROUP_SEP, RECORD_SEP

PROG_ID = "iTunes.Application"
TRACK_KIND_FILE = 1
PLAYLIST_KIND_USER = 2
SPECIAL_KIND_NONE = 0
RATING_KIND_USER = 0
ADD_TIMEOUT_S = 45.0
BUSY_TIMEOUT_S = 10.0
BUSY_CODES = {-2147418111, -2147417846}
BUSY_MESSAGE = "Close any pop-ups in iTunes and try again"
SONG_GONE = "That song is no longer in iTunes"
PLAYLIST_CHANGED = "The playlist changed in iTunes, check again"


class WorkerError(Exception):
    pass


def _signed(value: int) -> int:
    return value - (1 << 32) if value >= 1 << 31 else value


def _id_of(app: Any, item: Any) -> str:
    high = app.ITObjectPersistentIDHigh(item) & 0xFFFFFFFF
    low = app.ITObjectPersistentIDLow(item) & 0xFFFFFFFF
    return f"{high << 32 | low:016X}"


def _find(collection: Any, persistent_id: str) -> Any:
    value = int(persistent_id, 16)
    return collection.ItemByPersistentID(_signed(value >> 32), _signed(value & 0xFFFFFFFF))


def _find_track(app: Any, persistent_id: str) -> Any:
    return _find(app.LibraryPlaylist.Tracks, persistent_id)


def _need_track(app: Any, persistent_id: str) -> Any:
    track = _find_track(app, persistent_id)
    if track is None:
        raise WorkerError(SONG_GONE)
    return track


def _items(collection: Any) -> Iterator[Any]:
    for index in range(1, collection.Count + 1):
        yield collection.Item(index)


def _files(app: Any) -> Iterator[Any]:
    return (track for track in _items(app.LibraryPlaylist.Tracks) if track.Kind == TRACK_KIND_FILE)


def _playlists(app: Any) -> list[Any]:
    return [
        playlist
        for playlist in _items(app.LibrarySource.Playlists)
        if playlist.Kind == PLAYLIST_KIND_USER and not playlist.Smart and playlist.SpecialKind == SPECIAL_KIND_NONE
    ]


def _track_ids(app: Any, playlist: Any) -> list[str]:
    if playlist.Shuffle:
        raise WorkerError(f'Turn off shuffle for "{playlist.Name}" in iTunes and try again')
    tracks = playlist.Tracks
    return [_id_of(app, tracks.ItemByPlayOrder(index)) for index in range(1, tracks.Count + 1)]


def _append(app: Any, playlist: Any, tracks: list[Any]) -> None:
    expected = _track_ids(app, playlist) + [_id_of(app, track) for track in tracks]
    for track in tracks:
        playlist.AddTrack(track)
    if _track_ids(app, playlist) != expected:
        raise WorkerError(f'Sort "{playlist.Name}" by playlist order in iTunes and try again')


def _take_out(app: Any, playlist: Any, index: int) -> None:
    songs = app.LibraryPlaylist.Tracks.Count
    playlist.Tracks.ItemByPlayOrder(index).Delete()
    if app.LibraryPlaylist.Tracks.Count != songs:
        raise WorkerError("iTunes deleted a song instead of taking it out of the playlist")


def _set_art(track: Any, path: str) -> str:
    try:
        if track.Artwork.Count:
            track.Artwork.Item(1).SetArtworkFromFile(path)
        else:
            track.AddArtworkFromFile(path)
    except Exception as exc:
        return f"noart:{exc}"
    return "art" if track.Artwork.Count else "noart:iTunes didn't keep the cover art"


def media_folder(app: Any) -> str:
    library_file = app.LibraryXMLPath
    library = Path(library_file).parent if library_file else Path.home() / "Music" / "iTunes"
    return str(library / "iTunes Media" / "Music") if library.is_dir() else ""


def export_library(app: Any) -> str:
    tracks: list[str] = []
    locations: list[str] = []
    for track in _files(app):
        persistent_id = _id_of(app, track)
        fields = (track.Name, track.Artist, track.Album, track.AlbumArtist)
        tracks.append(FIELD_SEP.join([persistent_id, *(value or "" for value in fields)]))
        if track.Location:
            locations.append(f"{persistent_id}{FIELD_SEP}{track.Location}")
    return GROUP_SEP.join([RECORD_SEP.join(tracks), RECORD_SEP.join(locations), ""])


def export_missing_art(app: Any) -> str:
    return FIELD_SEP.join(_id_of(app, track) for track in _files(app) if not track.Artwork.Count)


def export_playlists(app: Any) -> str:
    return RECORD_SEP.join(
        FIELD_SEP.join([_id_of(app, playlist), playlist.Name, "", *_track_ids(app, playlist)]) for playlist in _playlists(app)
    )


def add_track(app: Any, path: str, art_path: str = "") -> str:
    status = app.LibraryPlaylist.AddFile(path)
    if status is None:
        raise WorkerError("iTunes couldn't add the file")
    deadline = time.monotonic() + ADD_TIMEOUT_S
    while status.InProgress:
        if time.monotonic() > deadline:
            raise WorkerError("iTunes took too long to add the file")
        time.sleep(0.1)
    if status.Tracks is None or not status.Tracks.Count:
        raise WorkerError("iTunes couldn't add the file")
    track = status.Tracks.Item(1)
    if track.AlbumArtist:
        track.AlbumArtist = ""
    art_state = "noart"
    if art_path:
        art_state = "art" if track.Artwork.Count else _set_art(track, art_path)
    return FIELD_SEP.join([_id_of(app, track), art_state, track.Location or path])


def update_track(app: Any, persistent_id: str, name: str, artist: str, album: str, art_path: str = "") -> str:
    track = _need_track(app, persistent_id)
    if name:
        track.Name = name
    if artist:
        track.Artist = artist
    if album:
        track.Album = album
    if track.AlbumArtist:
        track.AlbumArtist = ""
    return _set_art(track, art_path) if art_path else "noart"


def replace_track(app: Any, old_id: str, new_id: str) -> str:
    new_track = _need_track(app, new_id)
    old_track = _find_track(app, old_id)
    if old_track is None:
        return ""
    new_track.PlayedCount = old_track.PlayedCount
    if old_track.RatingKind == RATING_KIND_USER:
        new_track.Rating = old_track.Rating
    try:
        found = [(playlist, _track_ids(app, playlist)) for playlist in _playlists(app)]
        affected = [(playlist, track_ids) for playlist, track_ids in found if old_id in track_ids]
        for playlist, _ in affected:
            _append(app, playlist, [new_track])
    except Exception:
        new_file = Path(new_track.Location)
        new_track.Delete()
        new_file.unlink(missing_ok=True)
        raise
    for playlist, track_ids in affected:
        first = track_ids.index(old_id)
        tail = [new_track if track_id == old_id else _need_track(app, track_id) for track_id in track_ids[first + 1 :]]
        for index in range(len(track_ids), first, -1):
            _take_out(app, playlist, index)
        _append(app, playlist, tail)
    old_track.Delete()
    return ""


def relocate_track(app: Any, persistent_id: str, path: str) -> str:
    _need_track(app, persistent_id).Location = path
    return ""


def clear_album_artist(app: Any, *persistent_ids: str) -> str:
    missing: list[str] = []
    for persistent_id in persistent_ids:
        track = _find_track(app, persistent_id)
        if track is None:
            missing.append(persistent_id)
            continue
        track.AlbumArtist = ""
    return FIELD_SEP.join(missing)


def _span(change: str) -> tuple[int, int]:
    first, _, last = change[1:].partition(":")
    return int(first), int(last)


def _added_ids(track_ids: list[str], changes: tuple[str, ...]) -> list[str]:
    added: list[str] = []
    for change in changes:
        if not change.startswith("+"):
            continue
        if ":" not in change:
            added.append(change[1:])
            continue
        first, last = _span(change)
        added += track_ids[first - 1 : last]
    return added


def write_playlist(app: Any, persistent_id: str, name: str, _description: str, _art_path: str, expected: str, *changes: str) -> str:
    playlist = _find(app.LibrarySource.Playlists, persistent_id) if persistent_id else None
    if persistent_id and playlist is None:
        raise WorkerError("That playlist is no longer in iTunes")
    track_ids = _track_ids(app, playlist) if playlist is not None else []
    if FIELD_SEP.join(track_ids) != expected:
        raise WorkerError(PLAYLIST_CHANGED)
    additions = [_need_track(app, track_id) for track_id in _added_ids(track_ids, changes)]
    if playlist is None:
        playlist = app.CreatePlaylist(name)
    if playlist.Name != name:
        playlist.Name = name
    for change in changes:
        if change.startswith("-"):
            first, last = _span(change)
            for index in range(last, first - 1, -1):
                _take_out(app, playlist, index)
    if additions:
        _append(app, playlist, additions)
    return f"{_id_of(app, playlist)}{FIELD_SEP}noart"


def delete_playlist(app: Any, persistent_id: str) -> str:
    playlist = _find(app.LibrarySource.Playlists, persistent_id)
    if playlist is not None:
        playlist.Delete()
    return ""


COMMANDS = {
    command.__name__: command
    for command in (
        media_folder,
        export_library,
        export_missing_art,
        export_playlists,
        add_track,
        update_track,
        replace_track,
        relocate_track,
        clear_album_artist,
        write_playlist,
        delete_playlist,
    )
}


def _is_busy(exc: Exception) -> bool:
    return getattr(exc, "hresult", None) in BUSY_CODES


def _connect() -> Any:
    from win32com.client import dynamic

    deadline = time.monotonic() + BUSY_TIMEOUT_S
    while True:
        try:
            app = dynamic.Dispatch(PROG_ID)
            app.LibraryPlaylist.Tracks.Count
            return app
        except Exception as exc:
            if not _is_busy(exc) or time.monotonic() > deadline:
                raise
            time.sleep(0.5)


def _describe(exc: Exception) -> str:
    if _is_busy(exc):
        return BUSY_MESSAGE
    details: Optional[tuple] = getattr(exc, "excepinfo", None)
    return (details[2] if details else None) or str(exc) or "iTunes returned an error"


def main() -> int:
    sys.stdin.reconfigure(encoding="utf-8")
    sys.stdout.reconfigure(encoding="utf-8", newline="")
    sys.stderr.reconfigure(encoding="utf-8")
    request = json.load(sys.stdin)
    try:
        sys.stdout.write(COMMANDS[request["command"]](_connect(), *request["args"]))
    except Exception as exc:
        sys.stderr.write(_describe(exc))
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())

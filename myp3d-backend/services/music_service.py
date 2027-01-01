import os
import shutil
import subprocess
import sys
import tempfile
import threading
import unicodedata
from collections import Counter
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Generic, Iterable, Iterator, Optional, TypeVar

from models.library import BulkFailure, BulkResult, MP3Info
from models.music import MusicAlbumIssue, MusicChange, MusicDiff, MusicLogAction, MusicLogItem, MusicLogKind, MusicPair, MusicPlaylistSyncInfo, MusicSyncInfo, MusicSyncStatus, MusicTrack
from services import favorite_playlist, favorite_service, music_log_service
from services.audio_fingerprint import audio_fingerprint, cover_hash, covers_match
from services.config import BASE_DIR, OUTPUT_DIR
from services.cover_service import get_album_cover, make_square_cover
from services.db import connect as _connect
from services.filenames import safe_path_part
from services.mp3_service import list_mp3_infos
from services.errors import AppError

MatchKey = tuple[str, str]
JobT = TypeVar("JobT", MusicSyncInfo, MusicPlaylistSyncInfo)

SCRIPTS_DIR = BASE_DIR / "applescripts"
EXPORT_TIMEOUT_S = 300.0
TRACK_TIMEOUT_S = 60.0
FIELD_SEP = "\x1f"
RECORD_SEP = "\x1e"
GROUP_SEP = "\x1d"
NOT_AUTHORIZED_CODE = "-1743"
PUSH_CHANGES = ("title", "artist", "album", "art", "audio")
FAVORITE_PUSHES = {"favorite_music": True, "unfavorite_music": False}

SCHEMA = """
CREATE TABLE IF NOT EXISTS apple_missing_art (
    persistent_id TEXT PRIMARY KEY
)
"""


@dataclass
class _LibraryTrack:
    info: MusicTrack
    location: Optional[str] = None
    favorited: bool = False


@dataclass
class _Pair:
    track: MP3Info
    music: _LibraryTrack
    changes: list[MusicChange]


@dataclass
class _Match:
    pairs: list[_Pair]
    unpaired: list[MP3Info]
    loose: dict[str, Path]
    only_in_music: list[_LibraryTrack]


class JobSlot(Generic[JobT]):
    def __init__(self, kind: MusicLogKind, already_running: str, still_running: str) -> None:
        self.lock = threading.Lock()
        self.job: Optional[JobT] = None
        self._kind = kind
        self._already_running = already_running
        self._still_running = still_running

    def _syncing(self) -> bool:
        return self.job is not None and self.job.status == "syncing"

    def finish(self, job: JobT, status: MusicSyncStatus, error: Optional[str] = None) -> None:
        music_log_service.record_job(self._kind, job, status, error)
        with self.lock:
            job.status = status
            job.error = error

    def run(self, job: JobT, root: Path, run_sync: Callable[[JobT, Path], None]) -> None:
        try:
            run_sync(job, root)
        except Exception as exc:
            self.finish(job, "failed", exc.detail if isinstance(exc, AppError) else "The sync stopped unexpectedly")

    def start(self, job: JobT, folder: str, run_sync: Callable[[JobT, Path], None]) -> JobT:
        if not is_available():
            raise AppError(501, "Apple Music sync needs macOS")
        root = require_folder(folder)
        with self.lock:
            if self._syncing():
                raise AppError(409, self._already_running)
            self.job = job
        threading.Thread(target=self.run, args=(job, root, run_sync), daemon=True).start()
        return job.model_copy(deep=True)

    def get(self) -> Optional[JobT]:
        with self.lock:
            return self.job.model_copy(deep=True) if self.job is not None else None

    def dismiss(self) -> None:
        with self.lock:
            if self._syncing():
                raise AppError(409, self._still_running)
            self.job = None


_slot: JobSlot[MusicSyncInfo] = JobSlot("songs", "A sync with Apple Music is already running", "The sync with Apple Music is still running")


@contextmanager
def temp_image(data: Optional[bytes]) -> Iterator[Optional[str]]:
    if data is None:
        yield None
        return
    handle, path = tempfile.mkstemp(prefix="myp3d-cover-", suffix=".jpg")
    try:
        with os.fdopen(handle, "wb") as output:
            output.write(data)
        yield path
    finally:
        Path(path).unlink(missing_ok=True)


def init() -> None:
    with _connect() as conn:
        conn.execute(SCHEMA)


def is_available() -> bool:
    return sys.platform == "darwin"


def run_script(name: str, *args: str, timeout: float = EXPORT_TIMEOUT_S) -> str:
    if not is_available():
        raise AppError(501, "Apple Music sync needs macOS")
    try:
        result = subprocess.run(
            ["osascript", str(SCRIPTS_DIR / f"{name}.applescript"), *args],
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


def normalize_text(value: Optional[str]) -> str:
    return " ".join(unicodedata.normalize("NFC", value or "").casefold().split())


def _match_key(title: Optional[str], artist: Optional[str]) -> MatchKey:
    return normalize_text(title), normalize_text(artist)


def _local_key(track: MP3Info) -> MatchKey:
    return _match_key(track.title or Path(track.filename).stem, track.artist)


def _path_key(path: str) -> str:
    return unicodedata.normalize("NFC", os.path.normpath(path)).casefold()


def _read_library() -> list[_LibraryTrack]:
    tracks_text, _, rest = run_script("export_library").partition(GROUP_SEP)
    locations_text, _, favorites_text = rest.partition(GROUP_SEP)
    favorited = set(favorites_text.split(RECORD_SEP)) if favorites_text else set()
    locations: dict[str, str] = {}
    for record in locations_text.split(RECORD_SEP) if locations_text else []:
        persistent_id, _, location = record.partition(FIELD_SEP)
        if persistent_id and location:
            locations[persistent_id] = location

    tracks: list[_LibraryTrack] = []
    for record in tracks_text.split(RECORD_SEP) if tracks_text else []:
        persistent_id, name, artist, album, album_artist = (record.split(FIELD_SEP) + ["", "", "", ""])[:5]
        if not persistent_id:
            continue
        tracks.append(
            _LibraryTrack(
                info=MusicTrack(
                    persistent_id=persistent_id,
                    name=name,
                    artist=artist or None,
                    album=album or None,
                    album_artist=album_artist.strip() or None,
                ),
                location=locations.get(persistent_id),
                favorited=persistent_id in favorited,
            )
        )
    return tracks


def detect_folder() -> Optional[str]:
    roots = Counter(
        str(Path(track.location).parents[2])
        for track in _read_library()
        if track.location and len(Path(track.location).parents) > 3
    )
    if not roots:
        return None
    return roots.most_common(1)[0][0]


def _is_within(path: Path, ancestor: Path) -> bool:
    return any(os.path.samefile(candidate, ancestor) for candidate in (path, *path.parents))


def require_folder(folder: str) -> Path:
    path = Path(folder.strip()).expanduser()
    if not path.is_absolute() or not path.is_dir():
        raise AppError(400, "That folder doesn't exist")
    resolved = path.resolve()
    downloads = OUTPUT_DIR.resolve()
    if _is_within(resolved, downloads) or _is_within(downloads, resolved):
        raise AppError(400, "The Apple Music folder can't overlap the myp3d library")
    return resolved


def _music_file(track: _LibraryTrack) -> Optional[Path]:
    if not track.location:
        return None
    path = Path(track.location)
    return path if path.is_file() else None


def _folder_fingerprints(root: Path, skip: set[str]) -> dict[str, Path]:
    fingerprints: dict[str, Path] = {}
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [name for name in dirnames if not name.startswith(".")]
        for filename in filenames:
            if filename.startswith(".") or not filename.lower().endswith(".mp3"):
                continue
            path = os.path.join(dirpath, filename)
            if _path_key(path) in skip:
                continue
            fingerprint = audio_fingerprint(Path(path))
            if fingerprint is not None:
                fingerprints.setdefault(fingerprint, Path(path))
    return fingerprints


def _differs(ours: Optional[str], theirs: Optional[str]) -> bool:
    value = (ours or "").strip()
    return bool(value) and value != (theirs or "").strip()


def _changes(track: MP3Info, music: _LibraryTrack) -> list[MusicChange]:
    changes: list[MusicChange] = []
    if _differs(track.title, music.info.name):
        changes.append("title")
    if _differs(track.artist, music.info.artist):
        changes.append("artist")
    if _differs(track.album, music.info.album):
        changes.append("album")
    music_file = _music_file(music)
    if track.has_cover and music_file is not None:
        ours = cover_hash(OUTPUT_DIR / track.filename)
        if ours is not None and not covers_match(ours, cover_hash(music_file)):
            changes.append("art")
    return changes


def _audio_changes(fingerprint: Optional[str], music: _LibraryTrack) -> list[MusicChange]:
    music_file = _music_file(music)
    if fingerprint is None or music_file is None or music_file.suffix.lower() != ".mp3":
        return []
    return ["audio"] if audio_fingerprint(music_file) != fingerprint else []


def _first_unused(candidates: list[_LibraryTrack], used: set[str]) -> Optional[_LibraryTrack]:
    return next((candidate for candidate in candidates if candidate.info.persistent_id not in used), None)


def _match(root: Path, library: list[_LibraryTrack], local_tracks: list[MP3Info]) -> _Match:
    by_fingerprint: dict[str, list[_LibraryTrack]] = {}
    for music in library:
        music_file = _music_file(music)
        fingerprint = audio_fingerprint(music_file) if music_file is not None else None
        if fingerprint is not None:
            by_fingerprint.setdefault(fingerprint, []).append(music)

    used: set[str] = set()
    claimed: dict[str, _LibraryTrack] = {}
    pairs: list[_Pair] = []
    leftover: list[MP3Info] = []
    local_fingerprints: dict[str, Optional[str]] = {}

    for track in local_tracks:
        fingerprint = audio_fingerprint(OUTPUT_DIR / track.filename)
        local_fingerprints[track.filename] = fingerprint
        music = _first_unused(by_fingerprint.get(fingerprint, []), used) if fingerprint else None
        if music is not None:
            used.add(music.info.persistent_id)
            claimed[fingerprint] = music
            pairs.append(_Pair(track, music, _changes(track, music)))
        elif fingerprint in claimed:
            pairs.append(_Pair(track, claimed[fingerprint], []))
        else:
            leftover.append(track)

    by_key: dict[MatchKey, list[_LibraryTrack]] = {}
    for music in library:
        by_key.setdefault(_match_key(music.info.name, music.info.artist), []).append(music)

    unpaired: list[MP3Info] = []
    for track in leftover:
        music = _first_unused(by_key.get(_local_key(track), []), used)
        if music is not None:
            used.add(music.info.persistent_id)
            changes = _changes(track, music) or _audio_changes(local_fingerprints.get(track.filename), music)
            pairs.append(_Pair(track, music, changes))
        else:
            unpaired.append(track)

    loose: dict[str, Path] = {}
    if unpaired:
        library_paths = {_path_key(music.location) for music in library if music.location}
        folder_fingerprints = _folder_fingerprints(root, library_paths)
        for track in unpaired:
            fingerprint = local_fingerprints.get(track.filename)
            path = folder_fingerprints.pop(fingerprint, None) if fingerprint else None
            if path is not None:
                loose[track.filename] = path

    return _Match(
        pairs=pairs,
        unpaired=unpaired,
        loose=loose,
        only_in_music=[music for music in library if music.info.persistent_id not in used],
    )


def _apple_favorites(pairs: list[_Pair]) -> set[str]:
    return {pair.track.filename for pair in pairs if pair.music.favorited}


def _mark_favorites(pairs: list[_Pair], starred: set[str], snapshot: Optional[set[str]]) -> None:
    apple = _apple_favorites(pairs)
    for pair in pairs:
        filename = pair.track.filename
        in_apple, in_myp3d = filename in apple, filename in starred
        if in_apple == in_myp3d:
            continue
        if snapshot is None or in_myp3d == (filename in snapshot):
            pair.changes.append("favorite" if in_apple else "unfavorite")
        else:
            pair.changes.append("favorite_music" if in_myp3d else "unfavorite_music")


def _favorite_push(pair: _Pair) -> Optional[bool]:
    return next((FAVORITE_PUSHES[change] for change in pair.changes if change in FAVORITE_PUSHES), None)


def _push_favorites(pairs: list[_Pair]) -> dict[str, str]:
    problems: dict[str, str] = {}
    for state in (True, False):
        batch = [pair for pair in pairs if _favorite_push(pair) is state]
        if not batch:
            continue
        try:
            output = run_script("set_favorites", "true" if state else "false", *(pair.music.info.persistent_id for pair in batch))
        except AppError as exc:
            problems.update({pair.track.filename: exc.detail for pair in batch})
            continue
        missing = set(output.split(FIELD_SEP)) if output else set()
        problems.update(
            {
                pair.track.filename: "That song is no longer in Apple Music"
                for pair in batch
                if pair.music.info.persistent_id in missing
            }
        )
    return problems


def _missing_art() -> set[str]:
    with _connect() as conn:
        return {row["persistent_id"] for row in conn.execute("SELECT persistent_id FROM apple_missing_art")}


def _note_art(persistent_id: str, problem: Optional[str]) -> None:
    with _connect() as conn:
        if problem:
            conn.execute("INSERT OR IGNORE INTO apple_missing_art (persistent_id) VALUES (?)", (persistent_id,))
            return
        conn.execute("DELETE FROM apple_missing_art WHERE persistent_id = ?", (persistent_id,))


def _mark_missing_art(pairs: list[_Pair], missing: set[str]) -> None:
    seen: set[str] = set()
    for pair in pairs:
        persistent_id = pair.music.info.persistent_id
        if persistent_id in seen:
            continue
        seen.add(persistent_id)
        if pair.track.has_cover and persistent_id in missing and "art" not in pair.changes:
            pair.changes.append("art")


def _compare(root: Path) -> _Match:
    matched = _match(root, _read_library(), list_mp3_infos())
    _mark_missing_art(matched.pairs, _missing_art())
    _mark_favorites(matched.pairs, favorite_service.list_filenames(), favorite_service.apple_snapshot())
    return matched


def song_links(root: Path) -> tuple[dict[str, str], int]:
    matched = _compare(root)
    filenames: dict[str, str] = {}
    for pair in matched.pairs:
        filenames.setdefault(pair.music.info.persistent_id, pair.track.filename)
    pending = sum(1 for pair in matched.pairs if pair.changes) + len(matched.unpaired)
    return filenames, pending


def _track_sort_key(track: MP3Info) -> tuple[str, str]:
    return normalize_text(track.artist), normalize_text(track.title or track.filename)


def diff(folder: str) -> MusicDiff:
    root = require_folder(folder)
    matched = _compare(root)
    return MusicDiff(
        only_in_music=sorted(
            (music.info for music in matched.only_in_music),
            key=lambda track: (normalize_text(track.artist), normalize_text(track.name)),
        ),
        both=sorted(
            (MusicPair(track=pair.track, music=pair.music.info, changes=pair.changes) for pair in matched.pairs),
            key=lambda pair: _track_sort_key(pair.track),
        ),
        only_in_library=sorted(matched.unpaired, key=_track_sort_key),
    )


def check_art(folder: str) -> MusicDiff:
    require_folder(folder)
    output = run_script("export_missing_art")
    with _connect() as conn:
        conn.execute("DELETE FROM apple_missing_art")
        conn.executemany(
            "INSERT OR IGNORE INTO apple_missing_art (persistent_id) VALUES (?)",
            [(persistent_id,) for persistent_id in output.split(FIELD_SEP) if persistent_id],
        )
    return diff(folder)


def _album_artist_tracks() -> dict[str, list[MusicTrack]]:
    albums: dict[str, list[MusicTrack]] = {}
    for track in _read_library():
        if track.info.album_artist:
            albums.setdefault(normalize_text(track.info.album), []).append(track.info)
    return albums


def album_issues() -> list[MusicAlbumIssue]:
    issues = [
        MusicAlbumIssue(
            key=key,
            album=tracks[0].album,
            album_artists=list(dict.fromkeys(track.album_artist for track in tracks if track.album_artist)),
            artists=list(dict.fromkeys(track.artist for track in tracks if track.artist)),
            track_count=len(tracks),
        )
        for key, tracks in _album_artist_tracks().items()
    ]
    return sorted(issues, key=lambda issue: issue.key)


def clear_album_artists(keys: list[str]) -> BulkResult:
    albums = _album_artist_tracks()
    wanted = [key for key in dict.fromkeys(keys) if key in albums]
    ids = [track.persistent_id for key in wanted for track in albums[key]]
    if not ids:
        return BulkResult(success=True, updated=[], failed=[])
    try:
        output = run_script("clear_album_artist", *ids)
    except AppError as exc:
        return BulkResult(success=False, updated=[], failed=[BulkFailure(filename=key, detail=exc.detail) for key in wanted])
    missing = set(output.split(FIELD_SEP)) if output else set()
    failed = [
        BulkFailure(filename=key, detail="Some songs are no longer in Apple Music")
        for key in wanted
        if any(track.persistent_id in missing for track in albums[key])
    ]
    failed_keys = {failure.filename for failure in failed}
    return BulkResult(success=not failed, updated=[key for key in wanted if key not in failed_keys], failed=failed)


def _copy_into(root: Path, source: Path, track: MP3Info) -> Path:
    directory = root / safe_path_part(track.artist, "Unknown Artist") / safe_path_part(track.album, "Unknown Album")
    directory.mkdir(parents=True, exist_ok=True)
    stem = safe_path_part(track.title, safe_path_part(source.stem, "Unknown"))
    suffix = 0
    while True:
        target = directory / (f"{stem}.mp3" if suffix == 0 else f"{stem} {suffix}.mp3")
        try:
            with open(target, "xb") as output, open(source, "rb") as input_file:
                shutil.copyfileobj(input_file, output)
        except FileExistsError:
            suffix += 1
            continue
        except OSError:
            target.unlink(missing_ok=True)
            raise
        shutil.copystat(source, target)
        return target


def _square_cover(source: Path) -> Optional[bytes]:
    cover = get_album_cover([source])
    if cover is None:
        return None
    try:
        return make_square_cover(cover[0])[0]
    except ValueError:
        return None


def parse_art_state(state: str) -> Optional[str]:
    if state == "art":
        return None
    _, _, reason = state.partition(":")
    return reason.strip() or "Music didn't set the cover art"


def _add_one(root: Path, source: Path, track: MP3Info, existing: Optional[Path]) -> tuple[str, Path, Optional[str]]:
    with temp_image(_square_cover(source)) as art_path:
        target = existing if existing is not None else _copy_into(root, source, track)
        args = [str(target)] + ([art_path] if art_path else [])
        try:
            result = run_script("add_track", *args, timeout=TRACK_TIMEOUT_S)
        except AppError as exc:
            if existing is None and exc.status_code != 504:
                target.unlink(missing_ok=True)
            raise
        persistent_id, _, art_state = result.partition(FIELD_SEP)
        return persistent_id, target, None if art_path is None else parse_art_state(art_state)


@contextmanager
def _set_aside(file: Path) -> Iterator[None]:
    with tempfile.TemporaryDirectory(prefix="myp3d-replaced-") as holding:
        held = shutil.move(file, holding)
        try:
            yield
        except BaseException:
            shutil.move(held, file)
            raise


def _readd_one(root: Path, source: Path, pair: _Pair) -> tuple[str, Optional[str]]:
    old_file = _music_file(pair.music)
    persistent_id, target, art_problem = _add_one(root, source, pair.track, None)
    if old_file is None or not _is_within(old_file, root):
        run_script("replace_track", pair.music.info.persistent_id, persistent_id)
        return persistent_id, art_problem
    with _set_aside(old_file):
        run_script("replace_track", pair.music.info.persistent_id, persistent_id)
    try:
        target.replace(old_file)
    except OSError:
        return persistent_id, art_problem
    try:
        run_script("relocate_track", persistent_id, str(old_file), timeout=TRACK_TIMEOUT_S)
    except AppError:
        try:
            old_file.replace(target)
        except OSError:
            pass
    return persistent_id, art_problem


def _update_one(source: Path, pair: _Pair) -> Optional[str]:
    with temp_image(_square_cover(source) if "art" in pair.changes else None) as art_path:
        args = [
            pair.music.info.persistent_id,
            (pair.track.title or "").strip() if "title" in pair.changes else "",
            (pair.track.artist or "").strip() if "artist" in pair.changes else "",
            (pair.track.album or "").strip() if "album" in pair.changes else "",
        ] + ([art_path] if art_path else [])
        result = run_script("update_track", *args, timeout=TRACK_TIMEOUT_S)
        if "art" not in pair.changes:
            return None
        return parse_art_state(result) if art_path else "Couldn't read the cover art in myp3d"


def _log_item(track: MP3Info, action: MusicLogAction, changes: Iterable[MusicChange] = ()) -> MusicLogItem:
    return MusicLogItem(name=track.title or track.filename, artist=track.artist, action=action, changes=list(changes))


def _record_failure(job: MusicSyncInfo, filename: str, exc: Exception) -> None:
    detail = exc.detail if isinstance(exc, AppError) else str(exc) or "Couldn't sync the song"
    with _slot.lock:
        job.failed.append(BulkFailure(filename=filename, detail=detail))


def _run_sync(job: MusicSyncInfo, root: Path) -> None:
    try:
        matched = _compare(root)
    except Exception as exc:
        _slot.finish(job, "failed", exc.detail if isinstance(exc, AppError) else "Couldn't read the Apple Music library")
        return

    pushing = [pair for pair in matched.pairs if _favorite_push(pair) is not None]
    problems = _push_favorites(pushing)
    snapshot = _apple_favorites(matched.pairs)
    for pair in pushing:
        if pair.track.filename in problems:
            continue
        if _favorite_push(pair):
            snapshot.add(pair.track.filename)
        else:
            snapshot.discard(pair.track.filename)
    try:
        favorite_playlist.set_many(
            [pair.track.filename for pair in matched.pairs if "favorite" in pair.changes],
            [pair.track.filename for pair in matched.pairs if "unfavorite" in pair.changes],
        )
        favorite_service.save_apple_snapshot(snapshot)
    except Exception:
        _slot.finish(job, "failed", "Couldn't save the favourites")
        return

    updates = [pair for pair in matched.pairs if any(change in PUSH_CHANGES for change in pair.changes)]
    starring = [pair for pair in matched.pairs if pair.changes and not any(change in PUSH_CHANGES for change in pair.changes)]
    with _slot.lock:
        for filename, detail in problems.items():
            job.failed.append(BulkFailure(filename=filename, detail=detail))
    adds: list[MP3Info] = []
    seen: set[object] = set()
    for track in matched.unpaired:
        fingerprint = audio_fingerprint(OUTPUT_DIR / track.filename)
        keys = {_local_key(track)} | ({fingerprint} if fingerprint else set())
        if keys & seen:
            continue
        seen |= keys
        adds.append(track)

    with _slot.lock:
        job.total = len(starring) + len(updates) + len(adds)
        for pair in starring:
            if pair.track.filename in problems:
                continue
            job.updated += 1
            job.log.append(_log_item(pair.track, "updated", pair.changes))

    for pair in updates:
        source = OUTPUT_DIR / pair.track.filename
        try:
            if "audio" in pair.changes:
                persistent_id, art_problem = _readd_one(root, source, pair)
                _note_art(pair.music.info.persistent_id, None)
            else:
                persistent_id, art_problem = pair.music.info.persistent_id, _update_one(source, pair)
            _note_art(persistent_id, art_problem)
        except Exception as exc:
            _record_failure(job, source.name, exc)
            continue
        with _slot.lock:
            job.updated += 1
            unpushed = FAVORITE_PUSHES if pair.track.filename in problems else ()
            job.log.append(_log_item(pair.track, "updated", (change for change in pair.changes if change not in unpushed)))
            if art_problem:
                job.without_art.append(BulkFailure(filename=source.name, detail=art_problem))

    for track in adds:
        source = OUTPUT_DIR / track.filename
        try:
            persistent_id, _, art_problem = _add_one(root, source, track, matched.loose.get(track.filename))
            _note_art(persistent_id, art_problem)
        except Exception as exc:
            _record_failure(job, source.name, exc)
            continue
        with _slot.lock:
            job.added += 1
            job.log.append(_log_item(track, "added"))
            if art_problem:
                job.without_art.append(BulkFailure(filename=source.name, detail=art_problem))

    _slot.finish(job, "done")


def start_sync(folder: str) -> MusicSyncInfo:
    return _slot.start(MusicSyncInfo(status="syncing"), folder, _run_sync)


get_sync = _slot.get
dismiss_sync = _slot.dismiss

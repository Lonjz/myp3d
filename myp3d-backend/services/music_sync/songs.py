import os
import shutil
import tempfile
from collections import Counter
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator, Optional

from models.library import BulkFailure, BulkResult, MP3Info
from models.music import MusicAlbumIssue, MusicDiff, MusicPair, MusicSyncInfo, MusicTrack
from services import favorite_playlist, favorite_service
from services.audio_fingerprint import audio_fingerprint
from services.config import OUTPUT_DIR
from services.cover_service import get_album_cover, make_square_cover
from services.db import connect as _connect
from services.errors import AppError
from services.filenames import safe_path_part
from services.mp3_service import list_mp3_infos
from services.music_sync.jobs import JobSlot
from services.music_sync.matching import LibraryTrack, Match, Pair, is_within, local_key, match, normalize_text, track_file, track_sort_key
from services.music_sync.player import FIELD_SEP, GROUP_SEP, RECORD_SEP, TRACK_TIMEOUT_S, MusicPlayer

PUSH_CHANGES = ("title", "artist", "album", "art", "audio")
FAVORITE_PUSHES = {"favorite_music": True, "unfavorite_music": False}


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
    return reason.strip() or "The cover art wasn't set"


@contextmanager
def _set_aside(file: Path) -> Iterator[None]:
    with tempfile.TemporaryDirectory(prefix="myp3d-replaced-") as holding:
        held = shutil.move(file, holding)
        try:
            yield
        except BaseException:
            shutil.move(held, file)
            raise


def _apple_favorites(pairs: list[Pair]) -> set[str]:
    return {pair.track.filename for pair in pairs if pair.music.favorited}


def _favorite_push(pair: Pair) -> Optional[bool]:
    return next((FAVORITE_PUSHES[change] for change in pair.changes if change in FAVORITE_PUSHES), None)


def _mark_favorites(pairs: list[Pair], starred: set[str], snapshot: Optional[set[str]]) -> None:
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


class SongSync:
    def __init__(self, player: MusicPlayer) -> None:
        self.player = player
        self.slot: JobSlot[MusicSyncInfo] = JobSlot(
            f"A sync with {player.name} is already running", f"The sync with {player.name} is still running"
        )
        self._missing_art_table = f"{player.key}_missing_art"

    def init(self) -> None:
        with _connect() as conn:
            conn.execute(f"CREATE TABLE IF NOT EXISTS {self._missing_art_table} (persistent_id TEXT PRIMARY KEY)")

    def _read_library(self) -> list[LibraryTrack]:
        tracks_text, _, rest = self.player.run("export_library").partition(GROUP_SEP)
        locations_text, _, favorites_text = rest.partition(GROUP_SEP)
        favorited = set(favorites_text.split(RECORD_SEP)) if favorites_text else set()
        locations: dict[str, str] = {}
        for record in locations_text.split(RECORD_SEP) if locations_text else []:
            persistent_id, _, location = record.partition(FIELD_SEP)
            if persistent_id and location:
                locations[persistent_id] = location

        tracks: list[LibraryTrack] = []
        for record in tracks_text.split(RECORD_SEP) if tracks_text else []:
            persistent_id, name, artist, album, album_artist = (record.split(FIELD_SEP) + ["", "", "", ""])[:5]
            if not persistent_id:
                continue
            tracks.append(
                LibraryTrack(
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

    def detect_folder(self) -> Optional[str]:
        folder = self.player.default_folder()
        if folder:
            return folder
        roots = Counter(
            str(Path(track.location).parents[2])
            for track in self._read_library()
            if track.location and len(Path(track.location).parents) > 3
        )
        if not roots:
            return None
        return roots.most_common(1)[0][0]

    def require_folder(self, folder: str) -> Path:
        path = Path(folder.strip()).expanduser()
        if not path.is_dir() and str(path) == self.player.default_folder():
            path.mkdir(parents=True, exist_ok=True)
        if not path.is_absolute() or not path.is_dir():
            raise AppError(400, "That folder doesn't exist")
        resolved = path.resolve()
        downloads = OUTPUT_DIR.resolve()
        if is_within(resolved, downloads) or is_within(downloads, resolved):
            raise AppError(400, f"The {self.player.name} folder can't overlap the myp3d library")
        return resolved

    def _push_favorites(self, pairs: list[Pair]) -> dict[str, str]:
        problems: dict[str, str] = {}
        for state in (True, False):
            batch = [pair for pair in pairs if _favorite_push(pair) is state]
            if not batch:
                continue
            try:
                output = self.player.run("set_favorites", "true" if state else "false", *(pair.music.info.persistent_id for pair in batch))
            except AppError as exc:
                problems.update({pair.track.filename: exc.detail for pair in batch})
                continue
            missing = set(output.split(FIELD_SEP)) if output else set()
            problems.update(
                {
                    pair.track.filename: f"That song is no longer in {self.player.name}"
                    for pair in batch
                    if pair.music.info.persistent_id in missing
                }
            )
        return problems

    def _sync_favorites(self, pairs: list[Pair]) -> dict[str, str]:
        pushing = [pair for pair in pairs if _favorite_push(pair) is not None]
        problems = self._push_favorites(pushing)
        snapshot = _apple_favorites(pairs)
        for pair in pushing:
            if pair.track.filename in problems:
                continue
            if _favorite_push(pair):
                snapshot.add(pair.track.filename)
            else:
                snapshot.discard(pair.track.filename)
        favorite_playlist.set_many(
            [pair.track.filename for pair in pairs if "favorite" in pair.changes],
            [pair.track.filename for pair in pairs if "unfavorite" in pair.changes],
        )
        favorite_service.save_apple_snapshot(snapshot)
        return problems

    def _missing_art(self) -> set[str]:
        with _connect() as conn:
            return {row["persistent_id"] for row in conn.execute(f"SELECT persistent_id FROM {self._missing_art_table}")}

    def _note_art(self, persistent_id: str, problem: Optional[str]) -> None:
        with _connect() as conn:
            if problem:
                conn.execute(f"INSERT OR IGNORE INTO {self._missing_art_table} (persistent_id) VALUES (?)", (persistent_id,))
                return
            conn.execute(f"DELETE FROM {self._missing_art_table} WHERE persistent_id = ?", (persistent_id,))

    def _mark_missing_art(self, pairs: list[Pair], missing: set[str]) -> None:
        seen: set[str] = set()
        for pair in pairs:
            persistent_id = pair.music.info.persistent_id
            if persistent_id in seen:
                continue
            seen.add(persistent_id)
            if pair.track.has_cover and persistent_id in missing and "art" not in pair.changes:
                pair.changes.append("art")

    def _compare(self, root: Path) -> Match:
        matched = match(root, self._read_library(), list_mp3_infos())
        self._mark_missing_art(matched.pairs, self._missing_art())
        if self.player.syncs_favorites:
            _mark_favorites(matched.pairs, favorite_service.list_filenames(), favorite_service.apple_snapshot())
        return matched

    def song_links(self, root: Path) -> tuple[dict[str, str], int]:
        matched = self._compare(root)
        filenames: dict[str, str] = {}
        for pair in matched.pairs:
            filenames.setdefault(pair.music.info.persistent_id, pair.track.filename)
        pending = sum(1 for pair in matched.pairs if pair.changes) + len(matched.unpaired)
        return filenames, pending

    def diff(self, folder: str) -> MusicDiff:
        root = self.require_folder(folder)
        matched = self._compare(root)
        return MusicDiff(
            only_in_music=sorted(
                (music.info for music in matched.only_in_music),
                key=lambda track: (normalize_text(track.artist), normalize_text(track.name)),
            ),
            both=sorted(
                (MusicPair(track=pair.track, music=pair.music.info, changes=pair.changes) for pair in matched.pairs),
                key=lambda pair: track_sort_key(pair.track),
            ),
            only_in_library=sorted(matched.unpaired, key=track_sort_key),
        )

    def check_art(self, folder: str) -> MusicDiff:
        self.require_folder(folder)
        output = self.player.run("export_missing_art")
        with _connect() as conn:
            conn.execute(f"DELETE FROM {self._missing_art_table}")
            conn.executemany(
                f"INSERT OR IGNORE INTO {self._missing_art_table} (persistent_id) VALUES (?)",
                [(persistent_id,) for persistent_id in output.split(FIELD_SEP) if persistent_id],
            )
        return self.diff(folder)

    def _album_artist_tracks(self) -> dict[str, list[MusicTrack]]:
        albums: dict[str, list[MusicTrack]] = {}
        for track in self._read_library():
            if track.info.album_artist:
                albums.setdefault(normalize_text(track.info.album), []).append(track.info)
        return albums

    def album_issues(self) -> list[MusicAlbumIssue]:
        issues = [
            MusicAlbumIssue(
                key=key,
                album=tracks[0].album,
                album_artists=list(dict.fromkeys(track.album_artist for track in tracks if track.album_artist)),
                artists=list(dict.fromkeys(track.artist for track in tracks if track.artist)),
                track_count=len(tracks),
            )
            for key, tracks in self._album_artist_tracks().items()
        ]
        return sorted(issues, key=lambda issue: issue.key)

    def clear_album_artists(self, keys: list[str]) -> BulkResult:
        albums = self._album_artist_tracks()
        wanted = [key for key in dict.fromkeys(keys) if key in albums]
        ids = [track.persistent_id for key in wanted for track in albums[key]]
        if not ids:
            return BulkResult(success=True, updated=[], failed=[])
        try:
            output = self.player.run("clear_album_artist", *ids)
        except AppError as exc:
            return BulkResult(success=False, updated=[], failed=[BulkFailure(filename=key, detail=exc.detail) for key in wanted])
        missing = set(output.split(FIELD_SEP)) if output else set()
        failed = [
            BulkFailure(filename=key, detail=f"Some songs are no longer in {self.player.name}")
            for key in wanted
            if any(track.persistent_id in missing for track in albums[key])
        ]
        failed_keys = {failure.filename for failure in failed}
        return BulkResult(success=not failed, updated=[key for key in wanted if key not in failed_keys], failed=failed)

    def _add_one(self, root: Path, source: Path, track: MP3Info, existing: Optional[Path]) -> tuple[str, Path, Optional[str]]:
        with temp_image(_square_cover(source)) as art_path:
            target = existing if existing is not None else _copy_into(root, source, track)
            args = [str(target)] + ([art_path] if art_path else [])
            try:
                result = self.player.run("add_track", *args, timeout=TRACK_TIMEOUT_S)
            except AppError as exc:
                if existing is None and exc.status_code != 504:
                    target.unlink(missing_ok=True)
                raise
            persistent_id, art_state, *location = result.split(FIELD_SEP)
            stored = Path(location[0]) if location else target
            if existing is None and stored.is_file() and target.is_file() and not stored.samefile(target):
                target.unlink()
            return persistent_id, stored, None if art_path is None else parse_art_state(art_state)

    def _readd_one(self, root: Path, source: Path, pair: Pair) -> tuple[str, Optional[str]]:
        old_file = track_file(pair.music)
        persistent_id, target, art_problem = self._add_one(root, source, pair.track, None)
        if old_file is None or not is_within(old_file, root):
            self.player.run("replace_track", pair.music.info.persistent_id, persistent_id)
            return persistent_id, art_problem
        with _set_aside(old_file):
            self.player.run("replace_track", pair.music.info.persistent_id, persistent_id)
        try:
            target.replace(old_file)
        except OSError:
            return persistent_id, art_problem
        try:
            self.player.run("relocate_track", persistent_id, str(old_file), timeout=TRACK_TIMEOUT_S)
        except AppError:
            try:
                old_file.replace(target)
            except OSError:
                pass
        return persistent_id, art_problem

    def _update_one(self, source: Path, pair: Pair) -> Optional[str]:
        with temp_image(_square_cover(source) if "art" in pair.changes else None) as art_path:
            args = [
                pair.music.info.persistent_id,
                (pair.track.title or "").strip() if "title" in pair.changes else "",
                (pair.track.artist or "").strip() if "artist" in pair.changes else "",
                (pair.track.album or "").strip() if "album" in pair.changes else "",
            ] + ([art_path] if art_path else [])
            result = self.player.run("update_track", *args, timeout=TRACK_TIMEOUT_S)
            if "art" not in pair.changes:
                return None
            return parse_art_state(result) if art_path else "Couldn't read the cover art in myp3d"

    def _record_failure(self, job: MusicSyncInfo, filename: str, exc: Exception) -> None:
        detail = exc.detail if isinstance(exc, AppError) else str(exc) or "Couldn't sync the song"
        with self.slot.lock:
            job.failed.append(BulkFailure(filename=filename, detail=detail))

    def _run_sync(self, job: MusicSyncInfo, root: Path) -> None:
        try:
            matched = self._compare(root)
        except Exception as exc:
            self.slot.finish(job, "failed", exc.detail if isinstance(exc, AppError) else f"Couldn't read the {self.player.name} library")
            return

        problems: dict[str, str] = {}
        if self.player.syncs_favorites:
            try:
                problems = self._sync_favorites(matched.pairs)
            except Exception:
                self.slot.finish(job, "failed", "Couldn't save the favourites")
                return

        updates = [pair for pair in matched.pairs if any(change in PUSH_CHANGES for change in pair.changes)]
        starring = [pair for pair in matched.pairs if pair.changes and not any(change in PUSH_CHANGES for change in pair.changes)]
        with self.slot.lock:
            for filename, detail in problems.items():
                job.failed.append(BulkFailure(filename=filename, detail=detail))
        adds: list[MP3Info] = []
        seen: set[object] = set()
        for track in matched.unpaired:
            fingerprint = audio_fingerprint(OUTPUT_DIR / track.filename)
            keys = {local_key(track)} | ({fingerprint} if fingerprint else set())
            if keys & seen:
                continue
            seen |= keys
            adds.append(track)

        with self.slot.lock:
            job.total = len(starring) + len(updates) + len(adds)
            job.updated = sum(1 for pair in starring if pair.track.filename not in problems)

        for pair in updates:
            source = OUTPUT_DIR / pair.track.filename
            try:
                if "audio" in pair.changes:
                    persistent_id, art_problem = self._readd_one(root, source, pair)
                    self._note_art(pair.music.info.persistent_id, None)
                else:
                    persistent_id, art_problem = pair.music.info.persistent_id, self._update_one(source, pair)
                self._note_art(persistent_id, art_problem)
            except Exception as exc:
                self._record_failure(job, source.name, exc)
                continue
            with self.slot.lock:
                job.updated += 1
                if art_problem:
                    job.without_art.append(BulkFailure(filename=source.name, detail=art_problem))

        for track in adds:
            source = OUTPUT_DIR / track.filename
            try:
                persistent_id, _, art_problem = self._add_one(root, source, track, matched.loose.get(track.filename))
                self._note_art(persistent_id, art_problem)
            except Exception as exc:
                self._record_failure(job, source.name, exc)
                continue
            with self.slot.lock:
                job.added += 1
                if art_problem:
                    job.without_art.append(BulkFailure(filename=source.name, detail=art_problem))

        self.slot.finish(job, "done")

    def start_sync(self, folder: str) -> MusicSyncInfo:
        if not self.player.is_available():
            raise AppError(501, self.player.requirement)
        return self.slot.start(MusicSyncInfo(status="syncing"), self.require_folder(folder), self._run_sync)

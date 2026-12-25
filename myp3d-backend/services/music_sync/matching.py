import os
import unicodedata
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from models.library import MP3Info
from models.music import MusicChange, MusicTrack
from services.audio_fingerprint import audio_fingerprint, cover_hash, covers_match
from services.config import OUTPUT_DIR

MatchKey = tuple[str, str]


@dataclass
class LibraryTrack:
    info: MusicTrack
    location: Optional[str] = None
    favorited: bool = False


@dataclass
class Pair:
    track: MP3Info
    music: LibraryTrack
    changes: list[MusicChange]


@dataclass
class Match:
    pairs: list[Pair]
    unpaired: list[MP3Info]
    loose: dict[str, Path]
    only_in_music: list[LibraryTrack]


def normalize_text(value: Optional[str]) -> str:
    return " ".join(unicodedata.normalize("NFC", value or "").casefold().split())


def _match_key(title: Optional[str], artist: Optional[str]) -> MatchKey:
    return normalize_text(title), normalize_text(artist)


def local_key(track: MP3Info) -> MatchKey:
    return _match_key(track.title or Path(track.filename).stem, track.artist)


def _path_key(path: str) -> str:
    return unicodedata.normalize("NFC", os.path.normpath(path)).casefold()


def is_within(path: Path, ancestor: Path) -> bool:
    return any(os.path.samefile(candidate, ancestor) for candidate in (path, *path.parents))


def track_file(track: LibraryTrack) -> Optional[Path]:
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


def _changes(track: MP3Info, music: LibraryTrack) -> list[MusicChange]:
    changes: list[MusicChange] = []
    if _differs(track.title, music.info.name):
        changes.append("title")
    if _differs(track.artist, music.info.artist):
        changes.append("artist")
    if _differs(track.album, music.info.album):
        changes.append("album")
    music_file = track_file(music)
    if track.has_cover and music_file is not None:
        ours = cover_hash(OUTPUT_DIR / track.filename)
        if ours is not None and not covers_match(ours, cover_hash(music_file)):
            changes.append("art")
    return changes


def _audio_changes(fingerprint: Optional[str], music: LibraryTrack) -> list[MusicChange]:
    music_file = track_file(music)
    if fingerprint is None or music_file is None or music_file.suffix.lower() != ".mp3":
        return []
    return ["audio"] if audio_fingerprint(music_file) != fingerprint else []


def _first_unused(candidates: list[LibraryTrack], used: set[str]) -> Optional[LibraryTrack]:
    return next((candidate for candidate in candidates if candidate.info.persistent_id not in used), None)


def match(root: Path, library: list[LibraryTrack], local_tracks: list[MP3Info]) -> Match:
    by_fingerprint: dict[str, list[LibraryTrack]] = {}
    for music in library:
        music_file = track_file(music)
        fingerprint = audio_fingerprint(music_file) if music_file is not None else None
        if fingerprint is not None:
            by_fingerprint.setdefault(fingerprint, []).append(music)

    used: set[str] = set()
    claimed: dict[str, LibraryTrack] = {}
    pairs: list[Pair] = []
    leftover: list[MP3Info] = []
    local_fingerprints: dict[str, Optional[str]] = {}

    for track in local_tracks:
        fingerprint = audio_fingerprint(OUTPUT_DIR / track.filename)
        local_fingerprints[track.filename] = fingerprint
        music = _first_unused(by_fingerprint.get(fingerprint, []), used) if fingerprint else None
        if music is not None:
            used.add(music.info.persistent_id)
            claimed[fingerprint] = music
            pairs.append(Pair(track, music, _changes(track, music)))
        elif fingerprint in claimed:
            pairs.append(Pair(track, claimed[fingerprint], []))
        else:
            leftover.append(track)

    by_key: dict[MatchKey, list[LibraryTrack]] = {}
    for music in library:
        by_key.setdefault(_match_key(music.info.name, music.info.artist), []).append(music)

    unpaired: list[MP3Info] = []
    for track in leftover:
        music = _first_unused(by_key.get(local_key(track), []), used)
        if music is not None:
            used.add(music.info.persistent_id)
            changes = _changes(track, music) or _audio_changes(local_fingerprints.get(track.filename), music)
            pairs.append(Pair(track, music, changes))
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

    return Match(
        pairs=pairs,
        unpaired=unpaired,
        loose=loose,
        only_in_music=[music for music in library if music.info.persistent_id not in used],
    )


def track_sort_key(track: MP3Info) -> tuple[str, str]:
    return normalize_text(track.artist), normalize_text(track.title or track.filename)

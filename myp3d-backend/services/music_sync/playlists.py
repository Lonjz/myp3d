import json
import os
import tempfile
from collections import Counter
from dataclasses import asdict, dataclass, field, replace
from itertools import takewhile
from pathlib import Path
from typing import Optional

from models.library import BulkFailure
from models.music import MusicPlaylistAction, MusicPlaylistDiff, MusicPlaylistEntry, MusicPlaylistSyncInfo
from services import favorite_playlist, playlist_service
from services.db import connect as _connect
from services.db import now as _now
from services.cover_service import make_square_cover
from services.mp3_service import library_names
from services.music_sync.jobs import JobSlot
from services.music_sync.matching import normalize_text
from services.music_sync.player import FIELD_SEP, RECORD_SEP, TRACK_TIMEOUT_S, MusicPlayer
from services.music_sync.songs import SongSync, parse_art_state, temp_image
from services.playlist_service import PlaylistState
from services.errors import AppError

MUSIC_KEY_PREFIX = "music:"
PLAYLIST_TIMEOUT_S = 300.0


@dataclass
class ApplePlaylist:
    persistent_id: str
    name: str
    description: str
    track_ids: list[str]


@dataclass
class Snapshot:
    name: str = ""
    description: str = ""
    local: list[str] = field(default_factory=list)
    apple: list[str] = field(default_factory=list)
    cover: Optional[str] = None
    ordered: bool = False
    pending: bool = False


@dataclass
class Plan:
    key: str
    action: MusicPlaylistAction
    name: str
    description: str = ""
    playlist_id: Optional[str] = None
    persistent_id: Optional[str] = None
    local: list[str] = field(default_factory=list)
    apple: list[str] = field(default_factory=list)
    apple_tracks: list[str] = field(default_factory=list)
    apple_add: list[str] = field(default_factory=list)
    apple_remove: list[tuple[int, str]] = field(default_factory=list)
    write_local: bool = False
    write_apple: bool = False
    push_cover: bool = False
    left_out: int = 0
    has_cover: bool = False
    updated_at: Optional[str] = None
    refreshed: Optional[Snapshot] = None


def _take(order: list[str], counts: Counter) -> list[str]:
    remaining = Counter(counts)
    taken: list[str] = []
    for value in order:
        if remaining[value] > 0:
            remaining[value] -= 1
            taken.append(value)
    return taken


def _without(order: list[str], counts: Counter) -> list[str]:
    remaining = Counter(counts)
    kept: list[str] = []
    for value in reversed(order):
        if remaining[value] > 0:
            remaining[value] -= 1
            continue
        kept.append(value)
    return kept[::-1]


def _edit(track_ids: list[str], file_of: dict[str, str], target: list[str]) -> tuple[list[tuple[int, str]], list[str]]:
    matched = 0
    removals: list[tuple[int, str]] = []
    for index, track_id in enumerate(track_ids, 1):
        filename = file_of.get(track_id)
        if filename is None:
            continue
        if matched < len(target) and filename == target[matched]:
            matched += 1
            continue
        removals.append((index, track_id))
    return removals[::-1], target[matched:]


def _longest_run(track_ids: list[str], wanted: list[str]) -> tuple[int, int]:
    start, length = 0, 0
    for position, track_id in enumerate(track_ids):
        if track_id != wanted[0]:
            continue
        size = sum(1 for _ in takewhile(lambda pair: pair[0] == pair[1], zip(track_ids[position:], wanted)))
        if size > length:
            start, length = position + 1, size
    return start, length


def _to_changes(track_ids: list[str], removals: list[tuple[int, str]], additions: list[str]) -> list[str]:
    changes = [f"+{track_id}" for track_id in additions[:1]]
    waiting = additions[1:]
    while waiting:
        start, length = _longest_run(track_ids, waiting)
        changes.append(f"+{start}:{start + length - 1}" if length else f"+{waiting[0]}")
        waiting = waiting[max(length, 1):]

    ranges: list[tuple[int, int]] = []
    for index, _ in removals:
        if ranges and ranges[-1][0] == index + 1:
            ranges[-1] = (index, ranges[-1][1])
            continue
        ranges.append((index, index))
    return changes + [f"-{first}:{last}" for first, last in ranges]


def plan_sync(
    apple_playlists: list[ApplePlaylist],
    states: list[PlaylistState],
    links: dict[str, tuple[str, Snapshot]],
    file_of: dict[str, str],
    library: set[str],
    syncs_details: bool = True,
) -> list[Plan]:
    pid_of: dict[str, str] = {}
    for persistent_id, filename in file_of.items():
        pid_of.setdefault(filename, persistent_id)
    mappable = set(pid_of)

    def mapped(track_ids: list[str]) -> list[str]:
        return [file_of[track_id] for track_id in track_ids if track_id in file_of]

    def unmapped(track_ids: list[str]) -> int:
        return sum(1 for track_id in track_ids if track_id not in file_of)

    def desired(filenames: list[str]) -> list[str]:
        return [filename for filename in filenames if filename in mappable]

    def local_only(filenames: list[str]) -> int:
        return sum(1 for filename in filenames if filename not in mappable and filename in library)

    apple_by_id = {playlist.persistent_id: playlist for playlist in apple_playlists}
    linked_ids = {persistent_id for persistent_id, _ in links.values()}
    unlinked_apple: dict[str, list[ApplePlaylist]] = {}
    for playlist in apple_playlists:
        if playlist.persistent_id not in linked_ids:
            unlinked_apple.setdefault(normalize_text(playlist.name), []).append(playlist)

    plans: list[Plan] = []

    def paired_plan(state: PlaylistState, apple: ApplePlaylist, snapshot: Optional[Snapshot]) -> Plan:
        if not syncs_details:
            apple = replace(apple, description=state.description)
        apple_files = mapped(apple.track_ids)
        push_cover = syncs_details and state.cover_hash is not None and state.cover_hash != (snapshot.cover if snapshot else None)

        if snapshot is None:
            extra_in_apple = Counter(apple_files) - Counter(desired(state.filenames))
            local_result = _take(apple_files, extra_in_apple) + state.filenames
            name = state.name
            description = state.description or apple.description
        else:
            local_changed = (
                state.filenames != snapshot.local
                or state.name != snapshot.name
                or state.description != snapshot.description
            )
            if snapshot.ordered:
                apple_edited = apple_files not in (snapshot.apple, snapshot.apple[::-1])
            else:
                apple_edited = Counter(apple_files) != Counter(snapshot.apple)
            apple_changed = not snapshot.pending and (
                apple_edited
                or apple.name != snapshot.name
                or apple.description != snapshot.description
            )
            if apple_changed and not local_changed and snapshot.ordered:
                local_result = apple_files + [filename for filename in state.filenames if filename not in mappable]
                name, description = apple.name, apple.description
            elif apple_changed and not local_changed:
                local_counts, apple_counts = Counter(desired(state.filenames)), Counter(apple_files)
                local_result = _take(apple_files, apple_counts - local_counts) + _without(state.filenames, local_counts - apple_counts)
                name, description = apple.name, apple.description
            else:
                local_result = state.filenames
                name, description = state.name, state.description

        apple_result = desired(local_result)
        apple_remove, apple_add = _edit(apple.track_ids, file_of, apple_result)
        write_local = local_result != state.filenames or name != state.name or description != state.description
        write_apple = bool(apple_add or apple_remove) or name != apple.name or description != apple.description or push_cover
        if snapshot is None:
            action: MusicPlaylistAction = "link"
        elif write_local:
            action = "pull"
        elif write_apple:
            action = "push"
        else:
            action = "in_sync"
        current = Snapshot(name=name, description=description, local=local_result, apple=apple_result, cover=state.cover_hash, ordered=True)
        refreshed = current if action == "in_sync" and current != snapshot else None
        return Plan(
            key=state.id,
            action=action,
            name=name,
            description=description,
            playlist_id=state.id,
            persistent_id=apple.persistent_id,
            local=local_result,
            apple=apple_result,
            apple_tracks=apple.track_ids,
            apple_add=apple_add,
            apple_remove=apple_remove,
            write_local=write_local,
            write_apple=write_apple,
            push_cover=push_cover,
            left_out=unmapped(apple.track_ids) + local_only(local_result),
            has_cover=state.cover_hash is not None,
            updated_at=state.updated_at,
            refreshed=refreshed,
        )

    for state in states:
        link = links.get(state.id)
        if link is not None:
            persistent_id, snapshot = link
            apple = apple_by_id.get(persistent_id)
            if state.deleted_at is not None:
                if apple is not None:
                    plans.append(Plan(key=state.id, action="delete_music", name=apple.name, playlist_id=state.id, persistent_id=persistent_id))
            elif apple is None:
                plans.append(
                    Plan(
                        key=state.id,
                        action="delete_local",
                        name=state.name,
                        playlist_id=state.id,
                        persistent_id=persistent_id,
                        local=state.filenames,
                        has_cover=state.cover_hash is not None,
                        updated_at=state.updated_at,
                    )
                )
            else:
                plans.append(paired_plan(state, apple, snapshot))
            continue

        if state.deleted_at is not None:
            continue
        candidates = unlinked_apple.get(normalize_text(state.name))
        if candidates:
            plans.append(paired_plan(state, candidates.pop(0), None))
            continue
        target = desired(state.filenames)
        plans.append(
            Plan(
                key=state.id,
                action="export",
                name=state.name,
                description=state.description,
                playlist_id=state.id,
                local=state.filenames,
                apple=target,
                apple_add=target,
                write_apple=True,
                push_cover=syncs_details and state.cover_hash is not None,
                left_out=local_only(state.filenames),
                has_cover=state.cover_hash is not None,
                updated_at=state.updated_at,
            )
        )

    for candidates in unlinked_apple.values():
        for apple in candidates:
            apple_files = mapped(apple.track_ids)
            plans.append(
                Plan(
                    key=f"{MUSIC_KEY_PREFIX}{apple.persistent_id}",
                    action="import",
                    name=apple.name,
                    description=apple.description,
                    persistent_id=apple.persistent_id,
                    local=apple_files,
                    apple=apple_files,
                    write_local=True,
                    left_out=unmapped(apple.track_ids),
                )
            )

    return sorted(plans, key=lambda plan: (normalize_text(plan.name), plan.key))


def _to_entry(plan: Plan) -> MusicPlaylistEntry:
    return MusicPlaylistEntry(
        key=plan.key,
        name=plan.name,
        action=plan.action,
        track_count=len(plan.local),
        left_out=plan.left_out,
        playlist_id=plan.playlist_id,
        has_cover=plan.has_cover,
        updated_at=plan.updated_at,
    )


def _snapshot(playlist_id: str, plan: Plan) -> Snapshot:
    state = playlist_service.get_state(playlist_id)
    return Snapshot(
        name=plan.name,
        description=plan.description,
        local=state.filenames,
        apple=plan.apple,
        cover=state.cover_hash,
        ordered=True,
    )


class PlaylistSync:
    def __init__(self, player: MusicPlayer, songs: SongSync) -> None:
        self.player = player
        self.songs = songs
        self.slot: JobSlot[MusicPlaylistSyncInfo] = JobSlot(
            f"A playlist sync with {player.name} is already running", f"The playlist sync with {player.name} is still running"
        )
        self._links_table = f"{player.key}_playlist_links"

    def init(self) -> None:
        with _connect() as conn:
            conn.execute(
                f"CREATE TABLE IF NOT EXISTS {self._links_table} ("
                "playlist_id TEXT PRIMARY KEY, "
                "persistent_id TEXT NOT NULL UNIQUE, "
                "snapshot TEXT NOT NULL, "
                "synced_at TEXT NOT NULL)"
            )

    def _read_links(self) -> dict[str, tuple[str, Snapshot]]:
        with _connect() as conn:
            rows = conn.execute(f"SELECT playlist_id, persistent_id, snapshot FROM {self._links_table}").fetchall()
        return {row["playlist_id"]: (row["persistent_id"], Snapshot(**json.loads(row["snapshot"]))) for row in rows}

    def _save_link(self, playlist_id: str, persistent_id: str, snapshot: Snapshot) -> None:
        with _connect() as conn:
            conn.execute(f"DELETE FROM {self._links_table} WHERE persistent_id = ? AND playlist_id != ?", (persistent_id, playlist_id))
            conn.execute(
                f"INSERT INTO {self._links_table} (playlist_id, persistent_id, snapshot, synced_at) VALUES (?, ?, ?, ?) "
                "ON CONFLICT(playlist_id) DO UPDATE SET persistent_id = excluded.persistent_id, "
                "snapshot = excluded.snapshot, synced_at = excluded.synced_at",
                (playlist_id, persistent_id, json.dumps(asdict(snapshot)), _now()),
            )

    def rename_track(self, old: str, new: str) -> None:
        for playlist_id, (persistent_id, snapshot) in self._read_links().items():
            if old in snapshot.local or old in snapshot.apple:
                snapshot.local = [new if filename == old else filename for filename in snapshot.local]
                snapshot.apple = [new if filename == old else filename for filename in snapshot.apple]
                self._save_link(playlist_id, persistent_id, snapshot)

    def _mark_pending(self, playlist_id: str, persistent_id: str) -> None:
        _, snapshot = self._read_links().get(playlist_id, (persistent_id, Snapshot(ordered=True)))
        snapshot.pending = True
        self._save_link(playlist_id, persistent_id, snapshot)

    def _drop_link(self, playlist_id: str) -> None:
        with _connect() as conn:
            conn.execute(f"DELETE FROM {self._links_table} WHERE playlist_id = ?", (playlist_id,))

    def _read_playlists(self) -> list[ApplePlaylist]:
        output = self.player.run("export_playlists", timeout=PLAYLIST_TIMEOUT_S)
        playlists: list[ApplePlaylist] = []
        for record in output.split(RECORD_SEP) if output else []:
            fields = record.split(FIELD_SEP)
            if len(fields) < 3 or not fields[0]:
                continue
            playlists.append(
                ApplePlaylist(
                    persistent_id=fields[0],
                    name=fields[1],
                    description=fields[2].strip(),
                    track_ids=[value for value in fields[3:] if value],
                )
            )
        return playlists

    def _refresh_snapshots(self, plans: list[Plan]) -> None:
        for plan in plans:
            if plan.refreshed is not None:
                self._save_link(plan.playlist_id, plan.persistent_id, plan.refreshed)

    def diff(self, folder: str) -> MusicPlaylistDiff:
        file_of, songs_pending = self.songs.song_links(self.songs.require_folder(folder))
        plans = plan_sync(self._read_playlists(), playlist_service.list_states(), self._read_links(), file_of, library_names(), self.player.syncs_playlist_details)
        self._refresh_snapshots(plans)
        return MusicPlaylistDiff(
            songs_pending=songs_pending,
            only_in_music=[_to_entry(plan) for plan in plans if plan.action == "import"],
            in_sync=[_to_entry(plan) for plan in plans if plan.action == "in_sync"],
            to_sync=[_to_entry(plan) for plan in plans if plan.action not in ("import", "in_sync")],
        )

    def _write_apple(self, plan: Plan, persistent_id: Optional[str], file_of_pid: dict[str, str]) -> tuple[str, Optional[str]]:
        cover = playlist_service.get_cover(plan.playlist_id) if plan.push_cover and plan.playlist_id else None
        with temp_image(cover[0] if cover else None) as art_path:
            changes = _to_changes(plan.apple_tracks, plan.apple_remove, [file_of_pid[filename] for filename in plan.apple_add])
            result = self.player.run(
                "write_playlist",
                persistent_id or "",
                plan.name,
                plan.description,
                art_path or "",
                FIELD_SEP.join(plan.apple_tracks),
                *changes,
                timeout=PLAYLIST_TIMEOUT_S,
            )
        new_id, _, art_state = result.partition(FIELD_SEP)
        return new_id, parse_art_state(art_state) if art_path else None

    def _import_cover(self, playlist_id: str, persistent_id: str) -> Optional[str]:
        handle, path = tempfile.mkstemp(prefix="myp3d-playlist-art-")
        os.close(handle)
        try:
            state = self.player.run("export_playlist_art", persistent_id, path, timeout=TRACK_TIMEOUT_S)
            if state != "art":
                return parse_art_state(state) if ":" in state else None
            try:
                cover, _ = make_square_cover(Path(path).read_bytes())
            except ValueError as exc:
                return str(exc)
            playlist_service.set_cover(playlist_id, cover)
            return None
        finally:
            Path(path).unlink(missing_ok=True)

    def _apply(self, plan: Plan, file_of_pid: dict[str, str]) -> tuple[str, Optional[str]]:
        if plan.action == "import":
            detail = playlist_service.create(plan.name, plan.local, plan.description)
            art_problem = self._import_cover(detail.id, plan.persistent_id) if self.player.syncs_playlist_details else None
            self._save_link(detail.id, plan.persistent_id, _snapshot(detail.id, plan))
            return "created", art_problem

        if plan.action == "export":
            persistent_id, art_problem = self._write_apple(plan, None, file_of_pid)
            self._save_link(plan.playlist_id, persistent_id, _snapshot(plan.playlist_id, plan))
            return "created", art_problem

        if plan.action == "delete_local":
            playlist_service.delete(plan.playlist_id)
            self._drop_link(plan.playlist_id)
            return "deleted", None

        if plan.action == "delete_music":
            self.player.run("delete_playlist", plan.persistent_id, timeout=TRACK_TIMEOUT_S)
            self._drop_link(plan.playlist_id)
            return "deleted", None

        if plan.write_local:
            current = playlist_service.get_state(plan.playlist_id)
            favorite_playlist.update_playlist(
                plan.playlist_id,
                plan.name if plan.name != current.name else None,
                plan.local if plan.local != current.filenames else None,
                plan.description if plan.description != current.description else None,
            )
        art_problem = None
        persistent_id = plan.persistent_id
        if plan.write_apple:
            self._mark_pending(plan.playlist_id, plan.persistent_id)
            persistent_id, art_problem = self._write_apple(plan, plan.persistent_id, file_of_pid)
        self._save_link(plan.playlist_id, persistent_id, _snapshot(plan.playlist_id, plan))
        return "updated", art_problem

    def _run_sync(self, job: MusicPlaylistSyncInfo, root: Path) -> None:
        try:
            file_of, songs_pending = self.songs.song_links(root)
            if songs_pending:
                self.slot.finish(job, "failed", f"Sync the songs with {self.player.name} first")
                return
            plans = plan_sync(self._read_playlists(), playlist_service.list_states(), self._read_links(), file_of, library_names(), self.player.syncs_playlist_details)
        except Exception as exc:
            self.slot.finish(job, "failed", exc.detail if isinstance(exc, AppError) else f"Couldn't read {self.player.name} playlists")
            return

        pid_of: dict[str, str] = {}
        for persistent_id, filename in file_of.items():
            pid_of.setdefault(filename, persistent_id)

        self._refresh_snapshots(plans)
        chosen = [plan for plan in plans if plan.action != "in_sync"]
        with self.slot.lock:
            job.total = len(chosen)

        for plan in chosen:
            try:
                outcome, art_problem = self._apply(plan, pid_of)
            except Exception as exc:
                detail = exc.detail if isinstance(exc, AppError) else str(exc) or "Couldn't sync the playlist"
                with self.slot.lock:
                    job.failed.append(BulkFailure(filename=plan.name, detail=detail))
                continue
            with self.slot.lock:
                if outcome == "created":
                    job.created += 1
                elif outcome == "deleted":
                    job.deleted += 1
                else:
                    job.updated += 1
                if art_problem:
                    job.without_art.append(BulkFailure(filename=plan.name, detail=art_problem))

        favorite_playlist.ensure()
        self.slot.finish(job, "done")

    def start_sync(self, folder: str) -> MusicPlaylistSyncInfo:
        if not self.player.is_available():
            raise AppError(501, self.player.requirement)
        return self.slot.start(MusicPlaylistSyncInfo(status="syncing"), self.songs.require_folder(folder), self._run_sync)

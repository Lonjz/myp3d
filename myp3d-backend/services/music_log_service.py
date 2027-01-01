import json
import re
import sqlite3
import subprocess
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Iterable, Iterator, Optional

from models.music import MusicLogEntry, MusicLogItem, MusicLogKind, MusicLogStatus, MusicPlaylistSyncInfo, MusicSyncInfo
from services.db import connect as _connect
from services.errors import AppError

SCHEMA = """
CREATE TABLE IF NOT EXISTS music_log (
    id TEXT PRIMARY KEY,
    kind TEXT NOT NULL,
    started_at TEXT NOT NULL,
    data TEXT NOT NULL
)
"""

LIST_LIMIT = 200
LOG_RANGE = "7d"
LOG_TIMEOUT_S = 60.0
SETTLE_TIME = timedelta(seconds=10)
ABANDONED_AFTER = timedelta(days=1)
SONG_FILE_PART = 1

LOG_FILTER = (
    'process == "AMPDevicesAgent" AND ('
    'eventMessage BEGINSWITH "setup> device id" OR '
    'eventMessage BEGINSWITH "db> Loaded:" OR '
    'eventMessage BEGINSWITH "sync> setting syncInProgress" OR '
    'eventMessage BEGINSWITH "sync> device is synchronized" OR '
    'eventMessage BEGINSWITH "sync> copying track" OR '
    'eventMessage BEGINSWITH "sync> deleting track" OR '
    'eventMessage CONTAINS "\'AssetManifest\'" OR '
    'eventMessage CONTAINS "\'AssetMetrics\'" OR '
    'eventMessage CONTAINS "\'FileComplete\'" OR '
    'eventMessage CONTAINS "\'FileError\'")'
)

DEVICE_MODEL = re.compile(r"setup> device id (\w+), product type ([A-Za-z]+)")
MAC_COUNT = re.compile(r"db> Loaded: tracks = (\d+)")
SYNC_STATE = re.compile(r"sync> setting syncInProgress to (true|false) for device id (\w+)")
COPYING = re.compile(r'sync> copying track "(.*)", identifier "(-?\d+)"', re.DOTALL)
DELETING = re.compile(r'sync> deleting track "(.*)", identifier "-?\d+"', re.DOTALL)
LINK = re.compile(r"<ATHostMessageLink (\w+)>")
DEVICE_COUNT = re.compile(r'\bMusic =\s+\{[^}]*?"_Count" = (\d+)')
ASSET_ID = re.compile(r'AssetID = "?(-?\d+)"?;')
ASSET_PARTS = re.compile(r'AssetID = "?(-?\d+)"?;.*?AssetParts = (\d+);', re.DOTALL)


@dataclass
class _DeviceSync:
    device_id: str
    device: Optional[str]
    started_at: datetime
    mac_count: Optional[int]
    ended_at: Optional[datetime] = None
    synchronized: bool = False
    device_count: Optional[int] = None
    count_link: Optional[str] = None
    names: dict[str, str] = field(default_factory=dict)
    song_files: set[str] = field(default_factory=set)
    transferred: list[str] = field(default_factory=list)
    rejected: list[str] = field(default_factory=list)
    deleted: list[str] = field(default_factory=list)


def init() -> None:
    with _connect() as conn:
        conn.execute(SCHEMA)


def _save(entries: Iterable[MusicLogEntry]) -> None:
    with _connect() as conn:
        conn.executemany(
            "INSERT OR IGNORE INTO music_log (id, kind, started_at, data) VALUES (?, ?, ?, ?)",
            [(entry.id, entry.kind, entry.started_at.isoformat(), entry.model_dump_json()) for entry in entries],
        )


def list_entries() -> list[MusicLogEntry]:
    with _connect() as conn:
        rows = conn.execute("SELECT data FROM music_log ORDER BY started_at DESC LIMIT ?", (LIST_LIMIT,)).fetchall()
    return [MusicLogEntry.model_validate_json(row["data"]) for row in rows]


def record_job(kind: MusicLogKind, job: MusicSyncInfo | MusicPlaylistSyncInfo, status: MusicLogStatus, error: Optional[str]) -> None:
    items = [
        *job.log,
        *(MusicLogItem(name=failure.filename, action="failed", detail=failure.detail) for failure in job.failed),
        *(MusicLogItem(name=failure.filename, action="no_art", detail=failure.detail) for failure in job.without_art),
    ]
    entry = MusicLogEntry(
        id=f"{kind}:{job.started_at.isoformat()}",
        kind=kind,
        started_at=job.started_at,
        status=status,
        error=error,
        items=items,
    )
    try:
        _save([entry])
    except sqlite3.Error:
        return


def read_log() -> str:
    try:
        result = subprocess.run(
            ["/usr/bin/log", "show", "--last", LOG_RANGE, "--style", "ndjson", "--predicate", LOG_FILTER],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=LOG_TIMEOUT_S,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise AppError(502, "Couldn't read the macOS logs") from exc
    if result.returncode != 0:
        raise AppError(502, "Couldn't read the macOS logs")
    return result.stdout


def _messages(text: str) -> Iterator[tuple[datetime, str]]:
    for line in text.split("\n"):
        try:
            record = json.loads(line)
            yield datetime.strptime(record["timestamp"], "%Y-%m-%d %H:%M:%S.%f%z").astimezone(timezone.utc), record["eventMessage"]
        except (ValueError, KeyError, TypeError):
            continue


def _note_message(sync: _DeviceSync, message: str) -> None:
    if message.startswith("sync> device is synchronized"):
        sync.synchronized = True
    elif match := COPYING.match(message):
        sync.names[match[2]] = match[1]
    elif match := DELETING.match(message):
        sync.deleted.append(match[1])
    elif "'AssetManifest'" in message:
        sync.song_files |= {asset for asset, parts in ASSET_PARTS.findall(message) if int(parts) & SONG_FILE_PART}
    elif "'FileComplete'" in message and (match := ASSET_ID.search(message)):
        sync.transferred.append(match[1])
    elif "'FileError'" in message and (match := ASSET_ID.search(message)):
        sync.rejected.append(match[1])


def _note_device_count(sync: _DeviceSync, at: datetime, message: str) -> None:
    if not sync.synchronized or (sync.ended_at is not None and at - sync.ended_at >= SETTLE_TIME):
        return
    count, link = DEVICE_COUNT.search(message), LINK.match(message)
    if count is None or link is None or sync.count_link not in (None, link[1]):
        return
    sync.count_link = link[1]
    sync.device_count = int(count[1])


def _read_syncs(text: str) -> list[_DeviceSync]:
    syncs: list[_DeviceSync] = []
    models: dict[str, str] = {}
    mac_count: Optional[int] = None
    for at, message in _messages(text):
        if match := DEVICE_MODEL.match(message):
            models[match[1]] = match[2]
            continue
        if match := MAC_COUNT.match(message):
            mac_count = int(match[1])
            continue
        if match := SYNC_STATE.match(message):
            device_id = match[2]
            if match[1] == "true":
                syncs.append(_DeviceSync(device_id, models.get(device_id), at, mac_count))
                continue
            running = next((sync for sync in reversed(syncs) if sync.device_id == device_id), None)
            if running is not None and running.ended_at is None:
                running.ended_at = at
            continue
        if not syncs:
            continue
        sync = syncs[-1]
        if "'AssetMetrics'" in message:
            _note_device_count(sync, at, message)
            continue
        if sync.ended_at is None:
            _note_message(sync, message)
    return syncs


def _to_items(sync: _DeviceSync) -> list[MusicLogItem]:
    items: list[MusicLogItem] = []
    replaced = Counter(sync.deleted)
    failed = [asset for asset in dict.fromkeys(sync.rejected) if asset in sync.song_files and asset not in sync.transferred]
    for asset in dict.fromkeys(sync.transferred):
        name = sync.names.get(asset, "Unknown song")
        items.append(MusicLogItem(name=name, action="updated" if replaced[name] > 0 else "added"))
        replaced[name] -= 1
    failed_names = {sync.names.get(asset, "Unknown song") for asset in failed}
    copied_names = set(sync.names.values())
    for name in (+replaced).elements():
        if name not in failed_names:
            items.append(MusicLogItem(name=name, action="updated" if name in copied_names else "deleted"))
    items += [MusicLogItem(name=name, action="failed", detail="The file couldn't be copied") for name in sorted(failed_names)]
    return items


def _to_entries(syncs: list[_DeviceSync], now: datetime) -> list[MusicLogEntry]:
    entries: list[MusicLogEntry] = []
    for index, sync in enumerate(syncs):
        if sync.ended_at is None:
            restarted = any(later.device_id == sync.device_id for later in syncs[index + 1:])
            if not restarted and now - sync.started_at < ABANDONED_AFTER:
                continue
        elif now - sync.ended_at < SETTLE_TIME:
            continue
        entries.append(
            MusicLogEntry(
                id=f"device:{sync.device_id}:{sync.started_at.isoformat()}",
                kind="device",
                device=sync.device,
                started_at=sync.started_at,
                status="done" if sync.synchronized else "stopped",
                mac_count=sync.mac_count,
                device_count=sync.device_count,
                items=_to_items(sync),
            )
        )
    return entries


def collect() -> list[MusicLogEntry]:
    _save(_to_entries(_read_syncs(read_log()), datetime.now(timezone.utc)))
    return list_entries()

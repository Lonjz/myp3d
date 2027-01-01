import json
import sqlite3
from datetime import datetime, timedelta, timezone

import pytest

from models.music import MusicLogItem, MusicPlaylistSyncInfo, MusicSyncInfo
from services import favorite_service, music_log_service, music_playlist_service, music_service
from services.errors import AppError

PHONE = "AAAA1111"
TABLET = "BBBB2222"


class SyncLog:
    def __init__(self) -> None:
        self.at = datetime.now(timezone.utc) - timedelta(hours=1)
        self.lines: list[str] = []
        self.error: AppError | None = None

    def read(self) -> str:
        if self.error is not None:
            raise self.error
        return "\n".join([*self.lines, '{"count":1,"finished":1}'])

    def wait(self, seconds: float) -> None:
        self.at += timedelta(seconds=seconds)

    def say(self, message: str) -> None:
        self.wait(0.01)
        self.lines.append(json.dumps({"timestamp": self.at.strftime("%Y-%m-%d %H:%M:%S.%f%z"), "eventMessage": message}))

    def connect(self, device: str = PHONE, model: str = "iPhone18,3", mac_count: int = 10) -> None:
        self.say(f"db> Loaded: tracks = {mac_count}, instances = {mac_count}, playlists = 2, artists = 3, albums = 4")
        self.say(f"setup> device id {device}, product type {model}, product version 1.0")

    def begin(self, device: str = PHONE) -> None:
        self.say(f"sync> setting syncInProgress to true for device id {device}")

    def end(self, device: str = PHONE, synchronized: bool = True) -> None:
        if synchronized:
            self.say("sync> device is synchronized")
        self.say(f"sync> setting syncInProgress to false for device id {device}")

    def copying(self, name: str, asset: int) -> None:
        self.say(f'sync> copying track "{name}", identifier "{asset}", size = 4000000')

    def deleting(self, name: str, asset: int) -> None:
        self.say(f'sync> deleting track "{name}", identifier "{asset}"')

    def air(self, command: str, body: str, link: str = "0x1") -> None:
        self.say(f"<ATHostMessageLink {link}> --> '{command}':\n{{\n    Command = {command};\n    Params =     {{\n{body}\n    }};\n}}")

    def asks_for(self, **parts: int) -> None:
        assets = ",\n".join(
            f'{{\n AssetID = "{asset[1:]}";\n AssetType = Music;\n Variant = {{\n AssetParts = {value};\n }};\n }}' for asset, value in parts.items()
        )
        self.air("AssetManifest", f"AssetManifest = {{\n Media = (\n{assets}\n );\n }};")

    def copied(self, asset: int) -> None:
        value = f'"{asset}"' if asset < 0 else asset
        self.air("FileComplete", f'AssetID = {value};\n AssetPath = "Music/F00/AAAA.mp3";')

    def refused(self, asset: int) -> None:
        self.air("FileError", f'AssetID = "{asset}";\n ErrorCode = 16;')

    def counts(self, songs: int, link: str = "0x1") -> None:
        self.air("AssetMetrics", f'Book =  {{\n "_Count" = 3;\n }};\n Media =  {{\n Music =   {{\n "_Count" = {songs};\n "_PhysicalSize" = 1;\n }};\n }};', link)


@pytest.fixture
def log(monkeypatch) -> SyncLog:
    fake = SyncLog()
    monkeypatch.setattr(music_log_service, "read_log", fake.read)
    return fake


def items(entry) -> list[tuple[str, str]]:
    return [(item.action, item.name) for item in entry.items]


def test_only_the_songs_finder_transferred_are_listed(log, client):
    log.connect()
    log.begin()
    for asset, name in ((1, "Old One"), (2, 'The "New" One'), (-3, "Other New One")):
        log.copying(name, asset)
    log.copied(2)
    log.copied(-3)
    log.end()
    log.counts(10)

    response = client.post("/music/log/collect")
    assert response.status_code == 200
    [entry] = response.json()
    assert (entry["kind"], entry["device"], entry["status"]) == ("device", "iPhone", "done")
    assert (entry["device_count"], entry["mac_count"]) == (10, 10)
    assert [(item["action"], item["name"]) for item in entry["items"]] == [("added", 'The "New" One'), ("added", "Other New One")]
    assert client.get("/music/log").json() == [entry]


def test_a_replaced_song_is_an_update(log):
    log.connect()
    log.begin()
    log.deleting("Replaced", 1)
    log.deleting("Retagged", 2)
    log.deleting("Gone", 3)
    log.copying("Replaced", 11)
    log.copying("Retagged", 12)
    log.copied(11)
    log.end()

    [entry] = music_log_service.collect()
    assert items(entry) == [("updated", "Replaced"), ("updated", "Retagged"), ("deleted", "Gone")]


def test_the_device_count_is_the_last_one_sent_after_the_sync(log):
    log.connect(mac_count=10)
    log.counts(7)
    log.begin()
    log.counts(7)
    log.end()
    log.wait(1.5)
    log.counts(7)
    log.counts(9)
    log.counts(3, link="0x2")
    log.wait(20)
    log.counts(4)
    [entry] = music_log_service.collect()
    assert (entry.device_count, entry.mac_count) == (9, 10)


def test_missing_genius_data_is_ignored_but_a_missing_song_file_fails(log):
    log.connect()
    log.begin()
    log.copying("Genius Only", -1)
    log.copying("Broken", 2)
    log.asks_for(**{"_-1": 4, "_2": 3})
    log.refused(-1)
    log.refused(2)
    log.end()
    [entry] = music_log_service.collect()
    assert items(entry) == [("failed", "Broken")]


def test_a_sync_that_never_synchronized_is_stopped(log):
    log.connect()
    log.begin()
    log.end(synchronized=False)
    log.begin()
    log.end()
    newest, oldest = music_log_service.collect()
    assert (newest.status, oldest.status) == ("done", "stopped")
    assert oldest.device_count is None


def test_a_sync_cut_off_without_an_ending_is_stopped_once_the_device_syncs_again(log):
    log.connect()
    log.begin()
    log.begin()
    log.end()
    assert [entry.status for entry in music_log_service.collect()] == ["done", "stopped"]


def test_running_and_just_finished_syncs_wait_for_the_next_read(log):
    log.at = datetime.now(timezone.utc) - timedelta(seconds=2)
    log.connect()
    log.begin()
    assert music_log_service.collect() == []
    log.end()
    assert music_log_service.collect() == []


def test_reading_the_same_logs_again_adds_nothing(log):
    for device, model in ((PHONE, "iPhone18,3"), (TABLET, "iPad16,3")):
        log.connect(device, model)
        log.begin(device)
        log.end(device)
        log.wait(30)
    first = music_log_service.collect()
    assert [entry.device for entry in first] == ["iPad", "iPhone"]
    assert music_log_service.collect() == first


def test_saved_syncs_outlive_the_macos_logs(log):
    log.connect()
    log.begin()
    log.end()
    saved = music_log_service.collect()
    log.lines.clear()
    assert music_log_service.collect() == saved


def test_an_unreadable_log_keeps_the_saved_syncs(log, client):
    log.connect()
    log.begin()
    log.end()
    client.post("/music/log/collect")
    log.error = AppError(502, "Couldn't read the macOS logs")
    response = client.post("/music/log/collect")
    assert (response.status_code, response.json()["detail"]) == (502, "Couldn't read the macOS logs")
    assert len(client.get("/music/log").json()) == 1


@pytest.fixture
def songs(library, monkeypatch, tmp_path):
    library.add("good.mp3", "Good", "Artist", freq=330)
    library.add("bad.mp3", "Bad", "Artist", freq=440)
    library.add("starred.mp3", "Starred", "Artist", freq=550)
    favorite_service.set_many(["starred.mp3"], [])

    def run_script(name: str, *args: str, timeout: float = 0) -> str:
        fields, groups = music_service.FIELD_SEP, music_service.GROUP_SEP
        if name == "export_library":
            return f"{fields.join(['P1', 'Starred', 'Artist', '', ''])}{groups}{groups}"
        if name == "set_favorites":
            return ""
        if name == "add_track" and "Bad" in args[0]:
            raise AppError(502, "Music returned an error")
        if name == "add_track":
            return f"P2{fields}noart"
        raise AssertionError(f"Unexpected script {name}")

    monkeypatch.setattr(music_service, "run_script", run_script)
    return tmp_path


def sync_songs(root) -> MusicSyncInfo:
    job = MusicSyncInfo(status="syncing")
    music_service._run_sync(job, root)
    return job


def test_a_song_sync_is_saved_with_what_worked_and_what_failed(songs):
    favorite_service.save_apple_snapshot([])
    job = sync_songs(songs)
    [entry] = music_log_service.list_entries()
    assert (entry.kind, entry.status) == ("songs", "done")
    assert entry.items == [
        MusicLogItem(name="Starred", artist="Artist", action="updated", changes=["favorite_music"]),
        MusicLogItem(name="Good", artist="Artist", action="added"),
        MusicLogItem(name="bad.mp3", action="failed", detail="Music returned an error"),
    ]
    assert not {"log", "started_at"} & job.model_dump().keys()


def test_a_song_sync_finishes_even_when_its_log_cannot_be_saved(songs, monkeypatch):
    def broken(_):
        raise sqlite3.OperationalError("disk full")

    monkeypatch.setattr(music_log_service, "_save", broken)
    assert sync_songs(songs).status == "done"
    assert music_log_service.list_entries() == []


def test_a_playlist_sync_is_saved_with_what_worked_and_what_failed(monkeypatch, tmp_path):
    plans = [
        music_playlist_service.Plan(key="a", action="push", name="Pushed"),
        music_playlist_service.Plan(key="b", action="import", name="Broken"),
        music_playlist_service.Plan(key="c", action="in_sync", name="Same"),
    ]

    def apply(plan, _):
        if plan.name == "Broken":
            raise AppError(502, "Music returned an error")
        return "updated", "The track is busy"

    monkeypatch.setattr(music_playlist_service, "song_links", lambda _: ({}, 0))
    monkeypatch.setattr(music_playlist_service, "_read_playlists", lambda: [])
    monkeypatch.setattr(music_playlist_service, "plan_sync", lambda *_: plans)
    monkeypatch.setattr(music_playlist_service, "_apply", apply)
    music_playlist_service._run_sync(MusicPlaylistSyncInfo(status="syncing"), tmp_path)

    [entry] = music_log_service.list_entries()
    assert (entry.kind, entry.status) == ("playlists", "done")
    assert entry.items == [
        MusicLogItem(name="Pushed", action="updated", detail="Updated in Apple Music"),
        MusicLogItem(name="Broken", action="failed", detail="Music returned an error"),
        MusicLogItem(name="Pushed", action="no_art", detail="The track is busy"),
    ]


def test_a_failed_playlist_sync_is_saved_with_its_reason(monkeypatch, tmp_path):
    monkeypatch.setattr(music_playlist_service, "song_links", lambda _: ({}, 2))
    music_playlist_service._run_sync(MusicPlaylistSyncInfo(status="syncing"), tmp_path)
    [entry] = music_log_service.list_entries()
    assert (entry.status, entry.error) == ("failed", "Sync the songs with Apple Music first")

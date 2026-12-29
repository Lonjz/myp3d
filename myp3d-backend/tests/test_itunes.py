import json
import subprocess
import sys
from pathlib import Path

import pytest

from models.music import MusicPlaylistSyncInfo, MusicSyncInfo
from services import favorite_service, playlist_service, track_records
from services.config import BASE_DIR
from services.errors import AppError
from services.itunes import player as itunes_player
from services.itunes import worker
from services.itunes.sync import player, playlists, songs
from services.music_sync.player import FIELD_SEP
from services.music_sync.playlists import Snapshot
from tests.conftest import wait_for
from tests.fake_itunes import FakeITunes


@pytest.fixture
def itunes(monkeypatch, tmp_path) -> FakeITunes:
    fake = FakeITunes(tmp_path / "iTunes")
    fake.home.mkdir()
    monkeypatch.setattr(player, "run", fake.run)
    monkeypatch.setattr(player, "is_available", lambda: True)
    return fake


@pytest.fixture
def root(itunes) -> Path:
    return songs.require_folder(songs.detect_folder())


def sync_songs(root: Path) -> MusicSyncInfo:
    job = MusicSyncInfo(status="syncing")
    songs._run_sync(job, root)
    assert (job.status, job.failed) == ("done", [])
    return job


def sync_playlists(root: Path) -> MusicPlaylistSyncInfo:
    job = MusicPlaylistSyncInfo(status="syncing")
    playlists._run_sync(job, root)
    return job


def changes(root: Path) -> dict[str, list[str]]:
    return {pair.track.filename: pair.changes for pair in songs.diff(str(root)).both if pair.changes}


def actions(root: Path) -> dict[str, str]:
    diff = playlists.diff(str(root))
    return {entry.name: entry.action for entry in [*diff.only_in_music, *diff.in_sync, *diff.to_sync]}


@pytest.fixture
def three_songs(library, itunes, root) -> None:
    for name, freq in (("a", 220), ("b", 440), ("c", 880)):
        library.add(f"{name}.mp3", name.upper(), "Artist", "Album", seconds=2, freq=freq)
    assert sync_songs(root).added == 3


@pytest.fixture
def mix(three_songs, itunes, root, make_playlist) -> str:
    playlist_id = make_playlist("mix", ["a.mp3", "b.mp3", "c.mp3"], "my mix")
    assert sync_playlists(root).created == 1
    assert itunes.playlist("mix").names() == ["A", "B", "C"]
    return playlist_id


def test_a_new_library_gets_its_media_folder(itunes):
    folder = songs.detect_folder()
    assert folder == str(itunes.home / "iTunes Media" / "Music")
    assert not Path(folder).exists()
    assert songs.require_folder(folder).is_dir()
    with pytest.raises(AppError):
        songs.require_folder(str(itunes.home / "typo"))


def test_songs_tags_and_covers_reach_itunes(library, itunes, root):
    library.add("song.mp3", "Song", "Artist", "Album")
    assert sync_songs(root).added == 1
    track = itunes.track("Song")
    assert (track.Artist, track.Album, track.Artwork.Count) == ("Artist", "Album", 0)
    assert Path(track.Location) == root / "Artist" / "Album" / "Song.mp3"

    library.add("song.mp3", "New name", "Artist", "New album", cover=(20, 40, 200))
    assert changes(root) == {"song.mp3": ["title", "album", "art"]}
    assert sync_songs(root).updated == 1
    assert (track.Name, track.Album, track.Artwork.Count, changes(root)) == ("New name", "New album", 1, {})


def test_replaced_audio_keeps_plays_rating_and_playlist_spot(library, itunes, root, mix):
    old = itunes.track("B")
    old.PlayedCount, old.Rating, location = 7, 80, old.Location
    library.add("b.mp3", "B", "Artist", "Album", seconds=1, freq=440)
    assert changes(root) == {"b.mp3": ["audio"]}
    sync_songs(root)
    new = itunes.track("B")
    assert new is not old
    assert (new.PlayedCount, new.Rating, new.Location) == (7, 80, location)
    assert itunes.playlist("mix").names() == ["A", "B", "C"]
    assert len(itunes.tracks) == len(list(root.rglob("*.mp3"))) == 3
    assert (changes(root), actions(root)) == ({}, {"mix": "in_sync"})


def test_replacing_audio_in_a_sorted_playlist_changes_nothing(library, itunes, root, mix):
    itunes.playlist("mix").newest_first = True
    before = list(itunes.tracks)
    library.add("b.mp3", "B", "Artist", "Album", seconds=1, freq=440)
    job = MusicSyncInfo(status="syncing")
    songs._run_sync(job, root)
    assert [failure.detail for failure in job.failed] == ['Sort "mix" by playlist order in iTunes and try again']
    assert itunes.tracks == before
    assert itunes.playlist("mix").names() == ["A", "B", "C"]
    assert sorted(root.rglob("*.mp3")) == sorted(Path(track.Location) for track in before)


def test_a_copy_itunes_made_replaces_ours(library, itunes, root, tmp_path):
    itunes.media = tmp_path / "elsewhere"
    library.add("song.mp3", "Song", "Artist")
    sync_songs(root)
    assert Path(itunes.track("Song").Location).parent == itunes.media
    assert list(root.rglob("*.mp3")) == []
    assert changes(root) == {}


def test_a_song_already_in_the_folder_is_never_deleted(library, itunes, root, tmp_path):
    itunes.media = tmp_path / "elsewhere"
    source = library.add("song.mp3", "Song", "Artist")
    loose = root / "mine.mp3"
    loose.write_bytes(source.read_bytes())
    sync_songs(root)
    assert loose.is_file()


def test_stars_never_hold_up_the_sync(three_songs, itunes, root, star):
    star("a.mp3")
    assert changes(root) == {}
    assert playlists.diff(str(root)).songs_pending == 0
    assert "set_favorites" not in itunes.commands


def test_the_faves_playlist_carries_stars_both_ways(three_songs, itunes, root, star, make_playlist):
    make_playlist("faves")
    star("a.mp3", "b.mp3")
    sync_playlists(root)
    faves = itunes.playlist("faves")
    assert sorted(faves.names()) == ["A", "B"]

    faves.AddTrack(itunes.track("C"))
    next(entry for entry in faves.entries if entry.track.Name == "A").Delete()
    sync_playlists(root)
    assert favorite_service.list_filenames() == {"b.mp3", "c.mp3"}


def test_playlist_edits_go_both_ways(itunes, root, mix):
    playlist_service.update(mix, None, ["c.mp3", "a.mp3"], None)
    assert actions(root) == {"mix": "push"}
    sync_playlists(root)
    assert itunes.playlist("mix").names() == ["C", "A"]
    assert len(itunes.tracks) == 3

    itunes.playlist("mix").AddTrack(itunes.track("B"))
    itunes.playlist("mix").show("B", "A", "C")
    assert actions(root) == {"mix": "pull"}
    sync_playlists(root)
    assert playlist_service.get_state(mix).filenames == ["b.mp3", "a.mp3", "c.mp3"]
    assert actions(root) == {"mix": "in_sync"}


def test_songs_slotted_in_between_keep_their_order(library, itunes, root, mix):
    for name, freq in (("d", 300), ("e", 500), ("f", 700)):
        library.add(f"{name}.mp3", name.upper(), "Artist", "Album", seconds=2, freq=freq)
    sync_songs(root)
    playlist_service.update(mix, None, ["d.mp3", "a.mp3", "e.mp3", "b.mp3", "c.mp3", "f.mp3"], None)
    sync_playlists(root)
    assert itunes.playlist("mix").names() == ["D", "A", "E", "B", "C", "F"]
    assert (len(itunes.tracks), actions(root)) == (6, {"mix": "in_sync"})

    playlist_service.update(mix, None, ["d.mp3", "f.mp3", "a.mp3", "b.mp3", "c.mp3"], None)
    sync_playlists(root)
    assert itunes.playlist("mix").names() == ["D", "F", "A", "B", "C"]
    assert (len(itunes.tracks), actions(root)) == (6, {"mix": "in_sync"})


def test_empty_playlists_sync_both_ways(itunes, root, mix):
    itunes.CreatePlaylist("blank")
    assert actions(root) == {"mix": "in_sync", "blank": "import"}
    sync_playlists(root)
    [blank] = [state for state in playlist_service.list_states() if state.name == "blank"]
    assert blank.filenames == []

    playlist_service.update(blank.id, None, ["c.mp3", "a.mp3"], None)
    playlist_service.update(mix, None, [], None)
    sync_playlists(root)
    assert (itunes.playlist("blank").names(), itunes.playlist("mix").names()) == (["C", "A"], [])
    assert (len(itunes.tracks), actions(root)) == (3, {"mix": "in_sync", "blank": "in_sync"})


def test_a_playlist_edited_in_itunes_meanwhile_is_left_alone(itunes, root, mix):
    playlist = itunes.playlist("mix")
    playlist_id, _, _, *track_ids = worker.export_playlists(itunes).split(FIELD_SEP)
    playlist.show("C", "B", "A")
    with pytest.raises(worker.WorkerError, match="changed in iTunes"):
        worker.write_playlist(itunes, playlist_id, "renamed", "", "", FIELD_SEP.join(track_ids), "-1:3")
    assert (playlist.Name, playlist.names()) == ("mix", ["C", "B", "A"])


def test_playlists_made_in_itunes_come_in_and_deletions_carry_over(three_songs, itunes, root):
    made = itunes.CreatePlaylist("from itunes")
    for name in ("C", "A"):
        made.AddTrack(itunes.track(name))
    assert sync_playlists(root).created == 1
    [state] = playlist_service.list_states()
    assert (state.name, state.filenames) == ("from itunes", ["c.mp3", "a.mp3"])

    playlist_service.delete(state.id)
    assert sync_playlists(root).deleted == 1
    assert itunes.playlists == []


def test_descriptions_and_covers_stay_in_myp3d(itunes, root, mix):
    assert actions(root) == {"mix": "in_sync"}
    playlist_service.update(mix, None, None, "changed")
    playlist_service.set_cover(mix, b"not sent anywhere")
    assert actions(root) == {"mix": "in_sync"}

    itunes.playlist("mix").Name = "renamed"
    sync_playlists(root)
    state = playlist_service.get_state(mix)
    assert (state.name, state.description, state.cover_hash is not None) == ("renamed", "changed", True)


def test_a_shuffled_playlist_is_never_read(itunes, root, mix):
    itunes.playlist("mix").Shuffle = True
    itunes.playlist("mix").show("C", "A", "B")
    job = sync_playlists(root)
    assert (job.status, job.error) == ("failed", 'Turn off shuffle for "mix" in iTunes and try again')
    assert playlist_service.get_state(mix).filenames == ["a.mp3", "b.mp3", "c.mp3"]


def test_a_playlist_edit_stops_if_itunes_deletes_songs(itunes, root, mix):
    itunes.deletes_from_library = True
    playlist_service.update(mix, None, [], None)
    [failure] = sync_playlists(root).failed
    assert failure.detail == "iTunes deleted a song instead of taking it out of the playlist"
    assert len(itunes.tracks) == 2


def test_album_artists_can_be_cleared(three_songs, itunes, root):
    itunes.track("A").AlbumArtist = "Someone"
    [issue] = songs.album_issues()
    assert songs.clear_album_artists([issue.key]).success
    assert songs.album_issues() == []


def test_missing_covers_are_found(library, itunes, root):
    library.add("song.mp3", "Song", "Artist", cover=(200, 40, 40))
    sync_songs(root)
    itunes.track("Song").art = False
    songs.check_art(str(root))
    assert changes(root) == {"song.mp3": ["art"]}


def test_itunes_links_are_separate_from_apple_music(itunes, root, mix):
    from services.apple_music.sync import playlists as apple_playlists

    apple_playlists._save_link(mix, "PID", Snapshot(local=["a.mp3"], apple=["a.mp3"]))
    assert actions(root) == {"mix": "in_sync"}
    track_records.rename("a.mp3", "z.mp3")
    assert apple_playlists._read_links()[mix][1].local == ["z.mp3"]
    assert playlists._read_links()[mix][1].local == ["z.mp3", "b.mp3", "c.mp3"]


def test_the_route_runs_a_sync(library, itunes, client):
    library.add("song.mp3", "Song", "Artist")
    status = client.get("/itunes/status").json()
    assert (status["available"], status["problem"]) == (True, None)
    assert client.post("/itunes/sync", json={"folder": status["detected_folder"]}).status_code == 200
    wait_for(lambda: client.get("/itunes/sync").json()["status"] == "done", message="the sync")
    assert client.get("/itunes/sync").json()["added"] == 1


@pytest.mark.parametrize(
    ("platform", "installed", "newer_apps", "available", "problem"),
    [
        ("darwin", False, False, False, None),
        ("win32", False, False, False, "Install iTunes to sync your iPhone"),
        ("win32", True, False, True, None),
        ("win32", True, True, True, "iTunes can't sync your iPhone until you uninstall Apple Music and Apple Devices"),
    ],
)
def test_status_says_what_is_missing(client, monkeypatch, tmp_path, platform, installed, newer_apps, available, problem):
    monkeypatch.setattr(itunes_player.sys, "platform", platform)
    monkeypatch.setattr(itunes_player, "_is_installed", lambda: installed)
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    (tmp_path / "Packages" / ("AppleInc.AppleDevices_nzyj5cx40ttqa" if newer_apps else "Other")).mkdir(parents=True)
    status = client.get("/itunes/status?detect=false").json()
    assert (status["available"], status["problem"]) == (available, problem)


class BusyError(Exception):
    hresult = -2147418111


def test_a_busy_itunes_says_what_to_do():
    assert worker._describe(BusyError()) == "Close any pop-ups in iTunes and try again"


def test_the_worker_process_reports_errors_as_text():
    request = json.dumps({"command": "media_folder", "args": []})
    result = subprocess.run([sys.executable, "-m", "services.itunes.worker"], input=request, capture_output=True, encoding="utf-8", cwd=BASE_DIR)
    assert (result.returncode, result.stdout) == (1, "")
    assert result.stderr and "Traceback" not in result.stderr


def test_a_hung_itunes_times_out(monkeypatch):
    def hang(*args, timeout, **kwargs):
        raise subprocess.TimeoutExpired("worker", timeout)

    monkeypatch.setattr(player, "is_available", lambda: True)
    monkeypatch.setattr(itunes_player.subprocess, "run", hang)
    with pytest.raises(AppError) as error:
        player.run("export_library")
    assert error.value.status_code == 504

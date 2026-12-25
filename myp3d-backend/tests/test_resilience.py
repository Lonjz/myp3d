import time

from models.music import MusicPlaylistSyncInfo, MusicSyncInfo
from models.sync import SyncPeer
from services import db, sync_service
from services.apple_music import sync as apple_music
from tests.conftest import LIBRARY_DIR


def session(status: str) -> sync_service._Session:
    created = sync_service._Session(
        id="a" * 32,
        peer=SyncPeer(id="peer", name="Peer", host="127.0.0.1"),
        port=9,
        direction="outgoing",
        status=status,
    )
    sync_service._session = created
    return created


def test_a_crashing_device_sync_fails_instead_of_hanging(library, monkeypatch):
    def broken(_):
        raise ValueError("bad json from the peer")

    monkeypatch.setattr(sync_service, "_remote_manifest", broken)
    current = session("syncing")
    sync_service._pull_worker(current)
    assert (current.status, current.error) == ("failed", "The sync stopped unexpectedly")


def test_a_crashing_apple_music_sync_fails_instead_of_hanging(library, tmp_path):
    def broken(job, root):
        raise RuntimeError("osascript vanished")

    for sync, job in ((apple_music.songs, MusicSyncInfo(status="syncing")), (apple_music.playlists, MusicPlaylistSyncInfo(status="syncing"))):
        sync.slot.run(job, tmp_path, broken)
        assert (job.status, job.error) == ("failed", "The sync stopped unexpectedly")


def test_stale_sessions_do_not_block_new_ones(library, monkeypatch):
    monkeypatch.setattr(sync_service.discovery, "is_active", lambda: True)
    stale = session("paired")
    stale.created_at = time.monotonic() - sync_service.PAIRED_TIMEOUT_S - 1
    info = sync_service.receive_request("b" * 32, {"id": "other", "name": "Other"}, 8000, "127.0.0.2", "1.0.0")
    assert info.status == "incoming"
    assert stale.status == "cancelled"


def test_startup_uses_wal(library, client):
    with db.connect() as conn:
        assert conn.execute("PRAGMA journal_mode").fetchone()[0] == "wal"


def test_startup_removes_partial_files(library, make_client):
    leftover = LIBRARY_DIR / ".song.mp3.part"
    leftover.write_bytes(b"half a song")
    keep = library.add("keep.mp3", "Keep")
    with make_client():
        pass
    assert not leftover.exists()
    assert keep.exists()

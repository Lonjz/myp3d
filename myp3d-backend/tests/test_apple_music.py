from pathlib import Path

import pytest

from models.music import MusicSyncInfo
from services import music_service
from services.errors import AppError
from services.music_service import FIELD_SEP, GROUP_SEP, RECORD_SEP


class FakeMusic:
    def __init__(self) -> None:
        self.tracks: dict[str, tuple[str, str, str]] = {}
        self.art_replies: list[str] = []
        self.missing_art: list[str] = []
        self.trash_prompts: list[str] = []
        self.replace_fails = False

    def run_script(self, name: str, *args: str, timeout: float = 0) -> str:
        if name == "export_library":
            tracks = RECORD_SEP.join(FIELD_SEP.join([pid, title, artist, "", ""]) for pid, (title, artist, _) in self.tracks.items())
            locations = RECORD_SEP.join(f"{pid}{FIELD_SEP}{path}" for pid, (_, _, path) in self.tracks.items())
            return f"{tracks}{GROUP_SEP}{locations}{GROUP_SEP}"
        if name == "add_track":
            pid = f"P{len(self.tracks) + 1}"
            self.tracks[pid] = ("Song", "Artist", args[0])
            return f"{pid}{FIELD_SEP}{self.art_replies.pop(0)}"
        if name == "update_track":
            return self.art_replies.pop(0)
        if name == "replace_track":
            if Path(self.tracks[args[0]][2]).exists():
                self.trash_prompts.append(args[0])
            if self.replace_fails:
                raise AppError(502, "Music returned an error")
            del self.tracks[args[0]]
            return ""
        if name == "relocate_track":
            title, artist, _ = self.tracks[args[0]]
            self.tracks[args[0]] = (title, artist, args[1])
            return ""
        if name == "export_missing_art":
            return FIELD_SEP.join(self.missing_art)
        raise AssertionError(f"Unexpected script {name}")


@pytest.fixture
def music(monkeypatch) -> FakeMusic:
    fake = FakeMusic()
    monkeypatch.setattr(music_service, "run_script", fake.run_script)
    return fake


def sync(root) -> MusicSyncInfo:
    job = MusicSyncInfo(status="syncing")
    music_service._run_sync(job, root)
    return job


def changes(root) -> list[str]:
    [pair] = music_service.diff(str(root)).both
    return pair.changes


def test_a_cover_music_refused_stays_to_sync_until_it_is_set(library, music, tmp_path):
    library.add("song.mp3", "Song", "Artist", cover=(200, 40, 40))
    music.art_replies = ["noart:The track is busy"]
    assert [failure.detail for failure in sync(tmp_path).without_art] == ["The track is busy"]
    assert changes(tmp_path) == ["art"]

    music.art_replies = ["art"]
    assert sync(tmp_path).without_art == []
    assert changes(tmp_path) == []


def test_the_full_cover_check_finds_covers_music_lost(library, music, client, tmp_path):
    library.add("song.mp3", "Song", "Artist", cover=(200, 40, 40))
    music.art_replies = ["art"]
    sync(tmp_path)
    assert changes(tmp_path) == []

    music.missing_art = ["P1"]
    response = client.post("/music/art/check", json={"folder": str(tmp_path)})
    assert response.status_code == 200
    assert response.json()["both"][0]["changes"] == ["art"]

    music.missing_art = []
    client.post("/music/art/check", json={"folder": str(tmp_path)})
    assert changes(tmp_path) == []


@pytest.fixture
def new_audio(library, music, tmp_path) -> Path:
    library.add("song.mp3", "Song", "Artist", seconds=2)
    music.art_replies = ["noart", "noart"]
    sync(tmp_path)
    library.add("song.mp3", "Song", "Artist", seconds=1)
    assert changes(tmp_path) == ["audio"]
    return Path(music.tracks["P1"][2])


def test_replacing_the_audio_never_leaves_music_a_file_to_trash(library, music, new_audio, tmp_path):
    assert sync(tmp_path).updated == 1
    assert music.trash_prompts == []
    assert music.tracks == {"P2": ("Song", "Artist", str(new_audio))}
    assert list(tmp_path.rglob("*.mp3")) == [new_audio]
    assert changes(tmp_path) == []


def test_a_failed_replace_puts_the_old_file_back(library, music, new_audio, tmp_path):
    old_audio = new_audio.read_bytes()
    music.replace_fails = True
    assert [failure.detail for failure in sync(tmp_path).failed] == ["Music returned an error"]
    assert new_audio.read_bytes() == old_audio

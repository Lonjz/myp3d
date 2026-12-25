from typing import Optional

from fastapi import APIRouter, HTTPException, Query

from models.library import BulkResult
from models.music import (
    MusicAlbumFixRequest,
    MusicAlbumIssue,
    MusicDiff,
    MusicFolderRequest,
    MusicPlaylistDiff,
    MusicPlaylistSyncInfo,
    MusicStatus,
    MusicSyncInfo,
)
from services.errors import AppError
from services.music_sync.playlists import PlaylistSync
from services.music_sync.songs import SongSync


def _is_syncing(info: Optional[MusicSyncInfo | MusicPlaylistSyncInfo]) -> bool:
    return info is not None and info.status == "syncing"


def build_router(prefix: str, tag: str, songs: SongSync, playlists: PlaylistSync) -> APIRouter:
    router = APIRouter(prefix=prefix, tags=[tag])

    @router.get("/status", response_model=MusicStatus)
    def get_music_status(detect: bool = Query(True)):
        if not songs.player.is_available():
            return MusicStatus(available=False, problem=songs.player.problem())
        folder = None
        if detect:
            try:
                folder = songs.detect_folder()
            except AppError:
                pass
        return MusicStatus(available=True, detected_folder=folder, problem=songs.player.problem())

    @router.post("/diff", response_model=MusicDiff)
    def get_music_diff(payload: MusicFolderRequest):
        return songs.diff(payload.folder)

    @router.post("/sync", response_model=MusicSyncInfo)
    def start_music_sync(payload: MusicFolderRequest):
        if _is_syncing(playlists.slot.get()):
            raise HTTPException(status_code=409, detail="Wait for the playlist sync to finish")
        return songs.start_sync(payload.folder)

    @router.post("/art/check", response_model=MusicDiff)
    def check_music_art(payload: MusicFolderRequest):
        if _is_syncing(songs.slot.get()) or _is_syncing(playlists.slot.get()):
            raise HTTPException(status_code=409, detail="Wait for the sync to finish")
        return songs.check_art(payload.folder)

    @router.get("/sync", response_model=Optional[MusicSyncInfo])
    def get_music_sync():
        return songs.slot.get()

    @router.post("/sync/dismiss")
    def dismiss_music_sync():
        songs.slot.dismiss()
        return {"success": True}

    @router.post("/playlists/diff", response_model=MusicPlaylistDiff)
    def get_music_playlist_diff(payload: MusicFolderRequest):
        return playlists.diff(payload.folder)

    @router.post("/playlists/sync", response_model=MusicPlaylistSyncInfo)
    def start_music_playlist_sync(payload: MusicFolderRequest):
        if _is_syncing(songs.slot.get()):
            raise HTTPException(status_code=409, detail="Wait for the song sync to finish")
        return playlists.start_sync(payload.folder)

    @router.get("/playlists/sync", response_model=Optional[MusicPlaylistSyncInfo])
    def get_music_playlist_sync():
        return playlists.slot.get()

    @router.post("/playlists/sync/dismiss")
    def dismiss_music_playlist_sync():
        playlists.slot.dismiss()
        return {"success": True}

    @router.get("/albums", response_model=list[MusicAlbumIssue])
    def get_music_album_issues():
        return songs.album_issues()

    @router.post("/albums/fix", response_model=BulkResult)
    def fix_music_albums(payload: MusicAlbumFixRequest):
        if _is_syncing(songs.slot.get()) or _is_syncing(playlists.slot.get()):
            raise HTTPException(status_code=409, detail="Wait for the sync to finish")
        return songs.clear_album_artists(payload.keys)

    return router

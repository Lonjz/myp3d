from routers.music_routes import build_router
from services.apple_music.sync import playlists, songs

router = build_router("/music", "Music", songs, playlists)

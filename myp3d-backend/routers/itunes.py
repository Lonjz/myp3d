from routers.music_routes import build_router
from services.itunes.sync import playlists, songs

router = build_router("/itunes", "iTunes", songs, playlists)

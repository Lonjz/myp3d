from services.itunes.player import ITunesPlayer
from services.music_sync.playlists import PlaylistSync
from services.music_sync.songs import SongSync

player = ITunesPlayer()
songs = SongSync(player)
playlists = PlaylistSync(player, songs)

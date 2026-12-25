from services.apple_music.player import AppleMusicPlayer
from services.music_sync.playlists import PlaylistSync
from services.music_sync.songs import SongSync

player = AppleMusicPlayer()
songs = SongSync(player)
playlists = PlaylistSync(player, songs)

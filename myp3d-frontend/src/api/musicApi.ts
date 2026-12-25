import { apiFetch, jsonInit } from './mp3Api';
import type { BulkResult, MP3Info } from './mp3Api';

export interface MusicStatus {
  available: boolean;
  detected_folder: string | null;
  problem: string | null;
}

export interface MusicTrack {
  persistent_id: string;
  name: string;
  artist: string | null;
  album: string | null;
  album_artist: string | null;
}

export interface MusicAlbumIssue {
  key: string;
  album: string | null;
  album_artists: string[];
  artists: string[];
  track_count: number;
}

export type MusicChange =
  | 'title'
  | 'artist'
  | 'album'
  | 'art'
  | 'audio'
  | 'favorite'
  | 'unfavorite'
  | 'favorite_music'
  | 'unfavorite_music';

export interface MusicPair {
  track: MP3Info;
  music: MusicTrack;
  changes: MusicChange[];
}

export interface MusicDiff {
  only_in_music: MusicTrack[];
  both: MusicPair[];
  only_in_library: MP3Info[];
}

export interface MusicSync {
  status: 'syncing' | 'done' | 'failed';
  total: number;
  added: number;
  updated: number;
  failed: BulkResult['failed'];
  without_art: BulkResult['failed'];
  error: string | null;
}

export type MusicPlaylistAction =
  | 'import'
  | 'export'
  | 'pull'
  | 'push'
  | 'link'
  | 'delete_local'
  | 'delete_music'
  | 'in_sync';

export interface MusicPlaylistEntry {
  key: string;
  name: string;
  action: MusicPlaylistAction;
  track_count: number;
  left_out: number;
  playlist_id: string | null;
  has_cover: boolean;
  updated_at: string | null;
}

export interface MusicPlaylistDiff {
  songs_pending: number;
  only_in_music: MusicPlaylistEntry[];
  in_sync: MusicPlaylistEntry[];
  to_sync: MusicPlaylistEntry[];
}

export interface MusicPlaylistSync {
  status: 'syncing' | 'done' | 'failed';
  total: number;
  created: number;
  updated: number;
  deleted: number;
  failed: BulkResult['failed'];
  without_art: BulkResult['failed'];
  error: string | null;
}

export const createMusicApi = (base: string, name: string) => ({
  name,

  status(detect: boolean): Promise<MusicStatus> {
    return apiFetch(`${base}/status?detect=${detect}`, undefined, `Failed to check ${name}`);
  },

  diff(folder: string): Promise<MusicDiff> {
    return apiFetch(`${base}/diff`, jsonInit('POST', { folder }), `Failed to compare with ${name}`);
  },

  checkArt(folder: string): Promise<MusicDiff> {
    return apiFetch(`${base}/art/check`, jsonInit('POST', { folder }), `Failed to check the covers in ${name}`);
  },

  startSync(folder: string): Promise<MusicSync> {
    return apiFetch(`${base}/sync`, jsonInit('POST', { folder }), `Failed to sync with ${name}`);
  },

  syncStatus(): Promise<MusicSync | null> {
    return apiFetch(`${base}/sync`, undefined, `Failed to load the ${name} sync`);
  },

  dismiss(): Promise<{ success: boolean }> {
    return apiFetch(`${base}/sync/dismiss`, jsonInit('POST', {}), `Failed to close the ${name} sync`);
  },

  playlistDiff(folder: string): Promise<MusicPlaylistDiff> {
    return apiFetch(`${base}/playlists/diff`, jsonInit('POST', { folder }), `Failed to compare playlists with ${name}`);
  },

  startPlaylistSync(folder: string): Promise<MusicPlaylistSync> {
    return apiFetch(`${base}/playlists/sync`, jsonInit('POST', { folder }), `Failed to sync playlists with ${name}`);
  },

  playlistSyncStatus(): Promise<MusicPlaylistSync | null> {
    return apiFetch(`${base}/playlists/sync`, undefined, 'Failed to load the playlist sync');
  },

  dismissPlaylistSync(): Promise<{ success: boolean }> {
    return apiFetch(`${base}/playlists/sync/dismiss`, jsonInit('POST', {}), 'Failed to close the playlist sync');
  },

  albums(): Promise<MusicAlbumIssue[]> {
    return apiFetch(`${base}/albums`, undefined, 'Failed to check the album artists');
  },

  fixAlbums(keys: string[]): Promise<BulkResult> {
    return apiFetch(`${base}/albums/fix`, jsonInit('POST', { keys }), 'Failed to clear the album artists');
  },
});

export type MusicApi = ReturnType<typeof createMusicApi>;

export const appleMusicApi = createMusicApi('/music', 'Apple Music');
export const itunesApi = createMusicApi('/itunes', 'iTunes');

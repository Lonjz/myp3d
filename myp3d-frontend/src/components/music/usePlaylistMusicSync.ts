import { useEffect, useMemo, useRef } from 'react';
import type { MusicApi, MusicPlaylistDiff, MusicPlaylistSync } from '../../api/musicApi';
import { errorMessage } from '../../utils/formatters';
import { useToast } from '../messages/toastContext';
import { useMusicJob } from './useMusicJob';
import type { MusicJobApi } from './useMusicJob';

const playlistSync = (api: MusicApi): MusicJobApi<MusicPlaylistDiff, MusicPlaylistSync> => ({
  diff: api.playlistDiff,
  status: api.playlistSyncStatus,
  start: api.startPlaylistSync,
  dismiss: api.dismissPlaylistSync,
  doneEvent: 'playlists-changed',
  errors: {
    diff: `Failed to compare playlists with ${api.name}`,
    start: `Failed to sync playlists with ${api.name}`,
    dismiss: 'Failed to close the playlist sync',
  },
});

export function usePlaylistMusicSync(api: MusicApi, folder: string, active: boolean) {
  const { showError } = useToast();
  const { folderRef, setJob, scan, ...job } = useMusicJob(folder, useMemo(() => playlistSync(api), [api]));
  const startedRef = useRef(false);

  useEffect(() => {
    if (!active || startedRef.current || !folderRef.current.trim()) return;
    startedRef.current = true;

    const load = async () => {
      try {
        setJob(await api.playlistSyncStatus());
      } catch (err) {
        showError(errorMessage(err, 'Failed to load the playlist sync'));
      }
      await scan();
    };

    void load();
  }, [active, api, folder, folderRef, scan, setJob, showError]);

  return { scan, ...job };
}

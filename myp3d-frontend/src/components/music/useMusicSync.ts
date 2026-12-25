import { useEffect, useEffectEvent, useMemo, useRef, useState } from 'react';
import type { MusicApi, MusicDiff, MusicSync } from '../../api/musicApi';
import { usePersistentState } from '../../hooks/usePersistentState';
import { errorMessage } from '../../utils/formatters';
import { useToast } from '../messages/toastContext';
import { useMusicJob } from './useMusicJob';
import type { MusicJobApi } from './useMusicJob';
import { FOLDER_KEY } from './useMusicSource';
import type { MusicSource } from './useMusicSource';

const songSync = (api: MusicApi): MusicJobApi<MusicDiff, MusicSync> => ({
  diff: api.diff,
  status: api.syncStatus,
  start: api.startSync,
  dismiss: api.dismiss,
  doneEvent: 'favorites-changed',
  errors: {
    diff: `Failed to compare with ${api.name}`,
    start: `Failed to sync with ${api.name}`,
    dismiss: `Failed to close the ${api.name} sync`,
  },
});

export function useMusicSync({ api, status }: MusicSource) {
  const { showError } = useToast();
  const [folder, setFolder] = usePersistentState(FOLDER_KEY, '');
  const [loadFailed, setLoadFailed] = useState(false);
  const { folderRef, setJob, scan, ...job } = useMusicJob(folder, useMemo(() => songSync(api), [api]));
  const startedRef = useRef(false);

  const load = async () => {
    try {
      const current = await api.syncStatus();
      if (!folderRef.current.trim() && status.detected_folder) {
        folderRef.current = status.detected_folder;
        setFolder(status.detected_folder);
      }
      setJob(current);
      await scan();
    } catch (err) {
      setLoadFailed(true);
      showError(errorMessage(err, `Failed to check ${api.name}`));
    }
  };

  const loadOnce = useEffectEvent(() => {
    void load();
  });

  useEffect(() => {
    if (startedRef.current) return;
    startedRef.current = true;
    loadOnce();
  }, []);

  const retry = () => {
    setLoadFailed(false);
    void load();
  };

  const checkArt = () => scan(api.checkArt, `Failed to check the covers in ${api.name}`);

  return { loadFailed, retry, folder, setFolder, scan, checkArt, ...job };
}

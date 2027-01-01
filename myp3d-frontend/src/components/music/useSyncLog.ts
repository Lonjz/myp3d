import { useEffect, useEffectEvent, useRef, useState } from 'react';
import { musicApi } from '../../api/musicApi';
import type { MusicLogEntry } from '../../api/musicApi';
import { errorMessage } from '../../utils/formatters';
import { useToast } from '../messages/toastContext';

export function useSyncLog(available: boolean, open: boolean) {
  const { showError } = useToast();
  const [entries, setEntries] = useState<MusicLogEntry[] | null>(null);
  const [loadFailed, setLoadFailed] = useState(false);
  const [refreshing, setRefreshing] = useState(false);
  const refreshingRef = useRef(false);

  const refresh = async (notify: boolean) => {
    if (refreshingRef.current) return;
    refreshingRef.current = true;
    setRefreshing(true);
    try {
      setEntries(await musicApi.log());
      setLoadFailed(false);
    } catch (err) {
      setLoadFailed(true);
      if (notify && entries) showError(errorMessage(err, 'Failed to load the sync log'));
      refreshingRef.current = false;
      setRefreshing(false);
      return;
    }
    try {
      setEntries(await musicApi.collectLog());
    } catch (err) {
      if (notify) showError(errorMessage(err, 'Failed to read the macOS logs'));
    } finally {
      refreshingRef.current = false;
      setRefreshing(false);
    }
  };

  const visit = useEffectEvent(() => {
    void refresh(open);
  });

  useEffect(() => {
    if (available) visit();
  }, [available]);

  return { entries, loadFailed, refreshing, refresh };
}

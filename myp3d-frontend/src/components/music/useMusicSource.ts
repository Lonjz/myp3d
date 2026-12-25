import { appleMusicApi, itunesApi } from '../../api/musicApi';
import type { MusicApi, MusicStatus } from '../../api/musicApi';
import { useDetail } from '../../hooks/useDetail';
import { readStoredValue } from '../../hooks/usePersistentState';
import { errorMessage } from '../../utils/formatters';
import { useToast } from '../messages/toastContext';

export const FOLDER_KEY = 'music:folder';

export interface MusicSource {
  api: MusicApi;
  status: MusicStatus;
}

async function findSource(): Promise<MusicSource> {
  const detect = !readStoredValue(FOLDER_KEY, '').trim();
  const appleMusic = await appleMusicApi.status(detect);
  if (appleMusic.available) return { api: appleMusicApi, status: appleMusic };
  return { api: itunesApi, status: await itunesApi.status(detect) };
}

export function useMusicSource() {
  const { showError } = useToast();
  const { detail, failed, missing, reload } = useDetail(
    'source',
    findSource,
    () => undefined,
    (err) => showError(errorMessage(err, 'Failed to check Apple Music')),
  );
  return { source: detail, loadFailed: failed || missing, retry: () => void reload() };
}

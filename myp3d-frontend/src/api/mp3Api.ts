import { readStoredValue, writeStoredValue } from '../hooks/usePersistentState';
import { emitAppEvent, subscribeAppEvent } from '../utils/appEvents';

export const API_BASE = import.meta.env.VITE_API_BASE_URL || 'http://localhost:8000';
const ASSET_VERSION_KEY = 'asset-version';

export type CoverSize = 'thumb' | 'medium' | 'full';

function newAssetVersion(): string {
  const version = String(Date.now());
  writeStoredValue(ASSET_VERSION_KEY, version);
  return version;
}

let assetVersion = String(readStoredValue(ASSET_VERSION_KEY, '') || newAssetVersion());

subscribeAppEvent('library-changed', () => {
  assetVersion = newAssetVersion();
});

function coverUrl(path: string, size?: CoverSize): string {
  const params = new URLSearchParams();
  if (size) params.set('size', size);
  params.set('v', assetVersion);
  return `${API_BASE}${path}?${params.toString()}`;
}

export interface MP3Info {
  filename: string;
  title: string | null;
  artist: string | null;
  album: string | null;
  album_key?: string;
  has_cover: boolean;
  file_size: number;
  duration?: number | null;
  date_added?: string | null;
}

export interface DownloadRequest {
  url: string;
  custom_filename?: string;
  title?: string;
  artist?: string;
  album?: string;
  cover_image_base64?: string;
  cover_url?: string;
  start_time?: number;
  end_time?: number;
  overwrite?: boolean;
}

export interface YouTubeSearchResult {
  video_id: string;
  url: string;
  title: string;
  artist: string | null;
  album: string | null;
  thumbnail_url: string | null;
  duration: number | null;
  kind: 'song' | 'video';
  explicit: boolean | null;
  in_library: boolean;
  filename: string | null;
  cover_url: string | null;
}

export interface YouTubePlaylist {
  title: string;
  tracks: YouTubeSearchResult[];
  unavailable: number;
}

export interface YouTubeRelease {
  browse_id: string;
  title: string;
  year: string | null;
  kind: 'album' | 'single' | 'ep';
  thumbnail_url: string | null;
  in_library: boolean;
}

export interface YouTubeArtist {
  name: string;
  songs: YouTubeSearchResult[];
  releases: YouTubeRelease[];
}

export interface LibraryAlbum {
  name: string;
  album_key: string;
  has_cover: boolean;
}

export interface LibraryNames {
  artists: string[];
  albums: LibraryAlbum[];
}

export interface TagSuggestion {
  title: string;
  artist: string | null;
  album: string | null;
}

export interface TrimRange {
  start: number;
  end: number;
  duration: number;
}

interface MetadataUpdate {
  title?: string;
  artist?: string;
  album?: string;
  new_filename?: string;
}

export interface AlbumInfo {
  album_key: string;
  album_name: string;
  track_count: number;
  total_size: number;
  artists: string[];
  has_cover: boolean;
  cover_filename: string | null;
  date_added?: string | null;
}

export interface AlbumDetail {
  album: AlbumInfo;
  tracks: MP3Info[];
}

export interface LibraryStats {
  total_tracks: number;
  total_albums: number;
  total_artists: number;
  total_size: number;
  total_duration: number;
  total_favorites: number;
  average_size: number;
  average_duration: number;
  tracks_with_cover: number;
  health: {
    missing_title: number;
    missing_artist: number;
    missing_album: number;
    missing_cover: number;
    duplicates: number;
    unlisted: number;
  };
  top_artists: Array<{ name: string; track_count: number }>;
  top_albums: Array<{
    album_key: string;
    album_name: string;
    track_count: number;
    total_size: number;
    has_cover: boolean;
  }>;
  additions_by_month: Array<{ month: string; track_count: number; total_size: number }>;
  additions_by_day: Array<{ date: string; track_count: number }>;
  duration_histogram: Array<{ key: MP3DurationRange; label: string; track_count: number }>;
  recent_tracks: MP3Info[];
  favorite_tracks: MP3Info[];
}

export interface SearchResults {
  tracks: MP3Info[];
  albums: AlbumInfo[];
}

interface AlbumUpdateRequest {
  album_name: string;
  artist?: string;
}

export interface BulkTagUpdate {
  artist?: string;
  album?: string;
}

export interface BulkResult {
  success: boolean;
  updated: string[];
  failed: Array<{ filename: string; detail: string }>;
}

interface AlbumUpdateResponse {
  success: boolean;
  album_key: string;
  album_name: string;
  updated_tracks: number;
  message: string;
}

interface PaginationMeta {
  total: number;
  page: number;
  limit: number;
  total_pages: number;
  returned: number;
}

interface PaginatedMP3Response {
  items: MP3Info[];
  meta: PaginationMeta;
}

interface PaginatedAlbumResponse {
  items: AlbumInfo[];
  meta: PaginationMeta;
}

export type MP3FilterBy = 'all' | 'title' | 'artist' | 'filename' | 'album';
export type MP3SortBy = 'date_added' | 'filename' | 'size' | 'artist' | 'title' | 'album' | 'duration';
export type MP3DurationRange = 'any' | 'under-2' | '2-3' | '3-4' | '4-5' | '5-7' | 'over-7';
export type MP3Issue = 'any' | 'title' | 'artist' | 'album' | 'cover' | 'duplicate' | 'playlist';
export type AlbumSortBy = 'album_name' | 'track_count' | 'total_size' | 'date_added';
export type SortDirection = 'asc' | 'desc';

interface MP3ListPagedParams {
  page: number;
  limit: number;
  search?: string;
  filterBy?: MP3FilterBy;
  sortBy?: MP3SortBy;
  durationRange?: MP3DurationRange;
  sortDirection?: SortDirection;
  favoritesOnly?: boolean;
  issue?: MP3Issue;
}

interface AlbumListPagedParams {
  page: number;
  limit: number;
  search?: string;
  sortBy?: AlbumSortBy;
  sortDirection?: SortDirection;
}

export const UNREACHABLE_MESSAGE = "Can't reach myp3d. Is the backend running?";

export class ApiError extends Error {
  status: number | null;

  constructor(message: string, status: number | null) {
    super(message);
    this.status = status;
  }
}

export const isUnreachable = (error: unknown) => error instanceof ApiError && error.status === null;

export async function apiFetch<T>(path: string, init: RequestInit | undefined, fallbackError: string): Promise<T> {
  let res: Response;
  try {
    res = await fetch(`${API_BASE}${path}`, init);
  } catch (error) {
    if (init?.signal?.aborted) throw error;
    emitAppEvent('backend-unreachable');
    throw new ApiError(UNREACHABLE_MESSAGE, null);
  }
  if (!res.ok) {
    const error = await res.json().catch(() => ({}));
    throw new ApiError(error.detail || fallbackError, res.status);
  }
  return res.json() as Promise<T>;
}

export const jsonInit = (method: string, body: unknown): RequestInit => ({
  method,
  headers: { 'Content-Type': 'application/json' },
  body: JSON.stringify(body),
});

export function coverForm(file: File): FormData {
  const formData = new FormData();
  formData.append('cover', file);
  return formData;
}

const trackPath = (filename: string) => `/mp3s/${encodeURIComponent(filename)}`;
const albumPath = (albumKey: string) => `/albums/${encodeURIComponent(albumKey)}`;

function trackQuery(params: Omit<MP3ListPagedParams, 'page' | 'limit'>): URLSearchParams {
  return new URLSearchParams({
    search: params.search || '',
    filter_by: params.filterBy || 'all',
    sort_by: params.sortBy || 'date_added',
    sort_direction: params.sortDirection || 'desc',
    duration: params.durationRange || 'any',
    favorites: String(Boolean(params.favoritesOnly)),
    issue: params.issue || 'any',
  });
}

export const mp3Api = {
  download(request: DownloadRequest): Promise<{ success: boolean; filename: string; message: string }> {
    return apiFetch('/download', jsonInit('POST', request), 'Download failed');
  },

  listAllPaged({ page, limit, ...filters }: MP3ListPagedParams): Promise<PaginatedMP3Response> {
    const query = trackQuery(filters);
    query.set('page', String(page));
    query.set('limit', String(limit));
    return apiFetch(`/mp3s/paged?${query.toString()}`, undefined, 'Failed to fetch paged MP3 list');
  },

  listAll(params: Omit<MP3ListPagedParams, 'page' | 'limit'> = {}): Promise<MP3Info[]> {
    return apiFetch(`/mp3s/all?${trackQuery(params).toString()}`, undefined, 'Failed to fetch MP3 list');
  },

  async searchYouTube(query: string, limit = 12): Promise<YouTubeSearchResult[]> {
    const params = new URLSearchParams({ query, limit: String(limit) });
    const payload = await apiFetch<{ results?: YouTubeSearchResult[] }>(
      `/youtube/search?${params.toString()}`,
      undefined,
      'Failed to search YouTube',
    );
    return payload.results || [];
  },

  youtubePlaylist(url: string): Promise<YouTubePlaylist> {
    return apiFetch(`/youtube/playlist?${new URLSearchParams({ url }).toString()}`, undefined, "Couldn't open the playlist");
  },

  youtubeArtist(name: string): Promise<YouTubeArtist> {
    return apiFetch(`/youtube/artist?${new URLSearchParams({ name }).toString()}`, undefined, "Couldn't load the artist");
  },

  youtubeAlbum(browseId: string): Promise<YouTubePlaylist> {
    return apiFetch(`/youtube/album/${encodeURIComponent(browseId)}`, undefined, "Couldn't load the album");
  },

  youtubeSimilar(filename: string): Promise<YouTubePlaylist> {
    return apiFetch(`/youtube/similar?${new URLSearchParams({ filename }).toString()}`, undefined, "Couldn't find similar songs");
  },

  libraryNames(): Promise<LibraryNames> {
    return apiFetch('/mp3s/names', undefined, 'Failed to load library names');
  },

  songSuggestions(query: string): Promise<TagSuggestion[]> {
    return apiFetch(`/youtube/songs?${new URLSearchParams({ q: query }).toString()}`, undefined, 'Failed to search YouTube Music');
  },

  silenceBounds(url: string): Promise<TrimRange> {
    return apiFetch('/youtube/silence', jsonInit('POST', { url }), "Couldn't find the silence");
  },

  trackSilence(filename: string): Promise<TrimRange> {
    return apiFetch(`${trackPath(filename)}/silence`, undefined, "Couldn't find the silence");
  },

  trimTrack(filename: string, start: number, end: number): Promise<MP3Info> {
    return apiFetch(`${trackPath(filename)}/trim`, jsonInit('POST', { start, end }), "Couldn't trim the song");
  },

  getInfo(filename: string): Promise<MP3Info> {
    return apiFetch(`${trackPath(filename)}/info`, undefined, 'Failed to fetch MP3 info');
  },

  updateMetadata(filename: string, metadata: MetadataUpdate): Promise<{ success: boolean; filename: string }> {
    return apiFetch(`${trackPath(filename)}/metadata`, jsonInit('PUT', metadata), 'Update failed');
  },

  updateCover(filename: string, file: File): Promise<{ success: boolean }> {
    return apiFetch(`${trackPath(filename)}/cover`, { method: 'POST', body: coverForm(file) }, 'Cover update failed');
  },

  getCoverUrl(filename: string, size?: CoverSize): string {
    return coverUrl(`${trackPath(filename)}/cover`, size);
  },

  getFileUrl(filename: string): string {
    return `${API_BASE}${trackPath(filename)}`;
  },

  bulkUpdateTags(filenames: string[], tags: BulkTagUpdate): Promise<BulkResult> {
    return apiFetch('/mp3s/bulk/metadata', jsonInit('POST', { filenames, ...tags }), 'Bulk update failed');
  },

  bulkUpdateCover(filenames: string[], file: File): Promise<BulkResult> {
    const formData = coverForm(file);
    filenames.forEach((filename) => formData.append('filenames', filename));
    return apiFetch('/mp3s/bulk/cover', { method: 'POST', body: formData }, 'Bulk cover update failed');
  },

  bulkDelete(filenames: string[]): Promise<BulkResult> {
    return apiFetch('/mp3s/bulk/delete', jsonInit('POST', { filenames }), 'Bulk delete failed');
  },

  listAlbumsPaged(params: AlbumListPagedParams): Promise<PaginatedAlbumResponse> {
    const query = new URLSearchParams({
      page: String(params.page),
      limit: String(params.limit),
      search: params.search || '',
      sort_by: params.sortBy || 'album_name',
      sort_direction: params.sortDirection || 'asc',
    });
    return apiFetch(`/albums/paged?${query.toString()}`, undefined, 'Failed to fetch paged album list');
  },

  getAlbum(albumKey: string): Promise<AlbumDetail> {
    return apiFetch(albumPath(albumKey), undefined, 'Failed to fetch album details');
  },

  updateAlbum(albumKey: string, payload: AlbumUpdateRequest): Promise<AlbumUpdateResponse> {
    return apiFetch(albumPath(albumKey), jsonInit('PUT', payload), 'Album update failed');
  },

  updateAlbumCover(albumKey: string, file: File): Promise<{ success: boolean; updated_tracks: number; message: string }> {
    return apiFetch(`${albumPath(albumKey)}/cover`, { method: 'POST', body: coverForm(file) }, 'Album cover update failed');
  },

  getAlbumCoverUrl(albumKey: string, size?: CoverSize): string {
    return coverUrl(`${albumPath(albumKey)}/cover`, size);
  },

  getStats(): Promise<LibraryStats> {
    return apiFetch('/stats', undefined, 'Failed to fetch library stats');
  },

  clearServerCache(): Promise<{ success: boolean }> {
    return apiFetch('/cache/clear', { method: 'POST' }, 'Failed to clear cache');
  },

  searchLibrary(query: string, limit: number, signal?: AbortSignal): Promise<SearchResults> {
    const params = new URLSearchParams({ q: query, limit: String(limit) });
    return apiFetch(`/search?${params.toString()}`, { signal }, 'Failed to search library');
  },
};

import { AudioWaveform, DiscAlbum, Image as ImageIcon, MicVocal, Music, Star, StarOff } from 'lucide-react';
import type { LucideIcon } from 'lucide-react';
import type { MusicChange } from '../../api/musicApi';

export const CHANGE_ICONS: Record<MusicChange, LucideIcon> = {
  title: Music,
  artist: MicVocal,
  album: DiscAlbum,
  art: ImageIcon,
  audio: AudioWaveform,
  favorite: Star,
  unfavorite: StarOff,
  favorite_music: Star,
  unfavorite_music: StarOff,
};

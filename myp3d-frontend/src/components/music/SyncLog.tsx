import { useState } from 'react';
import { Check, CircleAlert, CircleQuestionMark, ImageOff, ListMusic, Music, PencilLine, Plus, ScrollText, Smartphone, Tablet, Trash2 } from 'lucide-react';
import type { LucideIcon } from 'lucide-react';
import type { MusicLogAction, MusicLogEntry, MusicLogItem } from '../../api/musicApi';
import { countOf, cx, formatDateTime, formatDayTime } from '../../utils/formatters';
import { rowOpenProps } from '../../utils/rowOpen';
import { ChangeBadge, Cover, DiffColumn, TrackText } from '../diff/DiffColumns';
import { Chip } from '../ui/Chip';
import { EmptyState } from '../ui/EmptyState';
import { CHANGE_ICONS } from './changeIcons';

const ACTIONS: Record<MusicLogAction, { icon: LucideIcon; label: string; problem?: boolean }> = {
  failed: { icon: CircleAlert, label: 'Failed', problem: true },
  no_art: { icon: ImageOff, label: 'No cover art set', problem: true },
  added: { icon: Plus, label: 'Added' },
  updated: { icon: PencilLine, label: 'Updated' },
  deleted: { icon: Trash2, label: 'Deleted' },
};

const ACTION_ORDER = Object.keys(ACTIONS) as MusicLogAction[];
const COUNTED_ACTIONS = ACTION_ORDER.filter((action) => !ACTIONS[action].problem);

const CHANGE_LABELS: Record<MusicLogItem['changes'][number], string> = {
  title: 'Title',
  artist: 'Artist',
  album: 'Album',
  art: 'Cover art',
  audio: 'Audio',
  favorite: 'Favourite in myp3d',
  unfavorite: 'Unfavourite in myp3d',
  favorite_music: 'Favourite in Apple Music',
  unfavorite_music: 'Unfavourite in Apple Music',
};

function describe(entry: MusicLogEntry): { icon: LucideIcon; name: string } {
  if (entry.kind === 'songs') return { icon: Music, name: 'Songs' };
  if (entry.kind === 'playlists') return { icon: ListMusic, name: 'Playlists' };
  return { icon: entry.device === 'iPad' ? Tablet : Smartphone, name: entry.device ?? 'Device' };
}

function syncProblems(entry: MusicLogEntry): string[] {
  const problems: string[] = [];
  if (entry.status === 'stopped') problems.push('Stopped early');
  if (entry.status === 'failed') problems.push(entry.error ?? 'Sync failed');
  if (entry.device_count !== null && entry.mac_count !== null && entry.device_count < entry.mac_count) {
    problems.push(`${countOf(entry.mac_count - entry.device_count, 'song')} missing on the device`);
  }
  return problems;
}

function Outcome({ entry }: { entry: MusicLogEntry }) {
  const problems = syncProblems(entry).length + entry.items.filter((item) => ACTIONS[item.action].problem).length;
  if (problems > 0) return <ChangeBadge icon={CircleAlert} label={countOf(problems, 'problem')} danger />;
  if (entry.kind === 'device' && (entry.device_count === null || entry.mac_count === null)) {
    return <ChangeBadge icon={CircleQuestionMark} label="Couldn't check the song count" />;
  }
  return <ChangeBadge icon={Check} label="No problems" />;
}

function LogRow({ entry, selected, onSelect }: { entry: MusicLogEntry; selected: boolean; onSelect: () => void }) {
  const { icon, name } = describe(entry);
  return (
    <li
      className={cx('music-row is-clickable health-row', selected && 'is-selected')}
      aria-current={selected || undefined}
      {...rowOpenProps<HTMLLIElement>(onSelect)}
    >
      <Cover icon={icon} />
      <TrackText title={name} sub={formatDayTime(entry.started_at)} />
      <span className="music-changes">
        {COUNTED_ACTIONS.map((action) => {
          const count = entry.items.filter((item) => item.action === action).length;
          const { icon: ActionIcon, label } = ACTIONS[action];
          return (
            count > 0 && (
              <span key={action} className="music-left-out" title={label} aria-label={`${label}: ${count}`}>
                <ActionIcon aria-hidden="true" />
                {count}
              </span>
            )
          );
        })}
        <Outcome entry={entry} />
      </span>
    </li>
  );
}

function ItemRow({ item, icon }: { item: MusicLogItem; icon: LucideIcon }) {
  const { icon: actionIcon, label, problem } = ACTIONS[item.action];
  return (
    <li className="music-row">
      <Cover icon={icon} />
      <TrackText title={item.name} sub={item.detail ?? item.artist ?? ''} />
      <span className="music-changes">
        {item.changes.map((change) => (
          <ChangeBadge key={change} icon={CHANGE_ICONS[change]} label={CHANGE_LABELS[change]} />
        ))}
        <ChangeBadge icon={actionIcon} label={label} danger={problem} />
      </span>
    </li>
  );
}

function LogDetails({ entry }: { entry: MusicLogEntry }) {
  const { icon: Icon, name } = describe(entry);
  const problems = syncProblems(entry);
  const items = [...entry.items].sort((a, b) => ACTION_ORDER.indexOf(a.action) - ACTION_ORDER.indexOf(b.action));
  const counts = `${entry.device_count ?? '-'} of ${entry.mac_count ?? '-'} songs on the device`;
  return (
    <section className="music-column glass" aria-label="Sync details">
      <header className="music-column__header">
        <span className="music-column__heading" title={name}>
          <Icon className="music-column__icon" aria-hidden="true" />
          <span>{formatDateTime(entry.started_at)}</span>
        </span>
        {entry.kind === 'device' && (
          <Chip icon={Music} className="sync-toolbar__push music-column__count" title={counts} label={counts}>
            {entry.device_count ?? '-'} / {entry.mac_count ?? '-'}
          </Chip>
        )}
      </header>
      {problems.length + items.length > 0 ? (
        <ul key={entry.id} className="music-rows">
          {problems.map((problem) => (
            <li key={problem} className="music-row">
              <Cover icon={Icon} />
              <TrackText title={problem} sub="" />
              <ChangeBadge icon={CircleAlert} label="Problem" danger />
            </li>
          ))}
          {items.map((item, index) => (
            <ItemRow key={`${item.action}:${item.name}:${index}`} item={item} icon={entry.kind === 'playlists' ? ListMusic : Music} />
          ))}
        </ul>
      ) : (
        <div className="music-column__empty" title="Nothing changed" role="img" aria-label="Nothing changed">
          <Check aria-hidden="true" />
        </div>
      )}
    </section>
  );
}

export function SyncLog({ entries }: { entries: MusicLogEntry[] }) {
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const selected = entries.find((entry) => entry.id === selectedId) ?? entries[0];

  if (!selected) return <EmptyState icon={ScrollText} label="No syncs yet" />;

  return (
    <div className="music-columns music-columns--log">
      <DiffColumn icon={ScrollText} label="Syncs" count={entries.length}>
        {entries.map((entry) => (
          <LogRow key={entry.id} entry={entry} selected={entry.id === selected.id} onSelect={() => setSelectedId(entry.id)} />
        ))}
      </DiffColumn>
      <LogDetails entry={selected} />
    </div>
  );
}

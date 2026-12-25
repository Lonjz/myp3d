import { screen } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import type { MusicStatus } from '../../src/api/musicApi';
import { backend } from '../fakeBackend';
import { makeTrack } from '../factories';
import { renderApp } from '../render';

const FOLDER = 'C:\\Users\\friend\\Music\\iTunes\\iTunes Media\\Music';
const READY: MusicStatus = { available: true, detected_folder: FOLDER, problem: null };

const seedItunes = (status: MusicStatus) => {
  backend.store.itunes.status = status;
  backend.store.itunes.songs.only_in_library = [makeTrack({ title: 'Dreams' })];
};

describe('MusicPage', () => {
  it('syncs songs with iTunes on Windows', async () => {
    seedItunes(READY);
    const { user } = renderApp('/music');

    expect(await screen.findByLabelText('Add to iTunes')).toBeInTheDocument();
    expect(screen.getByLabelText('iTunes folder')).toHaveValue(FOLDER);
    await user.click(screen.getByRole('button', { name: 'Sync 1 with iTunes' }));
    expect(await screen.findByRole('button', { name: 'Done' })).toBeInTheDocument();
    expect(backend.requestsTo('POST', '/itunes/sync')[0].body).toEqual({ folder: FOLDER });
  });

  it('compares playlists with iTunes', async () => {
    seedItunes(READY);
    backend.store.itunes.playlists.to_sync = [
      { key: 'mix', name: 'Road trip', action: 'push', track_count: 2, left_out: 0, playlist_id: null, has_cover: false, updated_at: null },
    ];
    const { user } = renderApp('/music');

    await screen.findByLabelText('Add to iTunes');
    await user.click(screen.getByRole('button', { name: /^Playlists/ }));
    expect(await screen.findByText('Road trip')).toBeInTheDocument();
    expect(screen.getByLabelText('Update in iTunes')).toBeInTheDocument();
  });

  it('says when iTunes is missing', async () => {
    seedItunes({ available: false, detected_folder: null, problem: 'Install iTunes to sync your iPhone' });
    renderApp('/music');
    expect(await screen.findByText('Install iTunes to sync your iPhone')).toBeInTheDocument();
  });

  it('warns about the newer Apple apps but still syncs', async () => {
    const problem = "iTunes can't sync your iPhone until you uninstall Apple Music and Apple Devices";
    seedItunes({ ...READY, problem });
    renderApp('/music');
    expect(await screen.findByLabelText(problem)).toBeInTheDocument();
    expect(await screen.findByRole('button', { name: 'Sync 1 with iTunes' })).toBeEnabled();
  });

  it('says where the page works on other systems', async () => {
    renderApp('/music');
    expect(await screen.findByText('macOS or Windows only')).toBeInTheDocument();
  });
});

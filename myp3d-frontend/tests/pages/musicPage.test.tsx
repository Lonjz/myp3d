import { screen, waitFor, within } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import { backend } from '../fakeBackend';
import { makeSyncLogEntry, makeSyncLogItem } from '../factories';
import { renderApp } from '../render';

const openLogs = async () => {
  const app = renderApp('/music');
  await app.user.click(await screen.findByRole('button', { name: 'Logs' }));
  return app;
};

const syncs = async () => within(await screen.findByRole('region', { name: 'Syncs' }));
const details = () => within(screen.getByRole('region', { name: 'Sync details' }));

describe('MusicPage logs', () => {
  it('opens the newest sync and switches to the one clicked', async () => {
    backend.seed({
      macOS: true,
      syncLog: [
        makeSyncLogEntry({ items: [makeSyncLogItem({ name: 'Dreams' })] }),
        makeSyncLogEntry({ kind: 'playlists', device: null, items: [makeSyncLogItem({ name: 'Road Trip', action: 'updated', detail: 'Updated in myp3d' })] }),
      ],
    });
    const { user } = await openLogs();

    expect((await syncs()).getByText('iPhone')).toBeInTheDocument();
    expect(details().getByText('Dreams')).toBeInTheDocument();
    expect(details().getByLabelText('10 of 10 songs on the device')).toBeInTheDocument();

    await user.click((await syncs()).getByText('Playlists'));
    expect(details().getByText('Road Trip')).toBeInTheDocument();
    expect(details().getByText('Updated in myp3d')).toBeInTheDocument();
    expect(details().queryByText('Dreams')).not.toBeInTheDocument();
  });

  it('marks syncs with missing or failed songs', async () => {
    backend.seed({
      macOS: true,
      syncLog: [
        makeSyncLogEntry({
          device_count: 9,
          items: [
            makeSyncLogItem({ name: 'Dreams' }),
            makeSyncLogItem({ name: 'Songbird', action: 'failed', detail: "The file couldn't be copied" }),
          ],
        }),
        makeSyncLogEntry({ device: 'iPad' }),
        makeSyncLogEntry({ device: 'iPad', device_count: null }),
      ],
    });
    await openLogs();

    expect((await syncs()).getByLabelText('2 problems')).toBeInTheDocument();
    expect((await syncs()).getByLabelText('No problems')).toBeInTheDocument();
    expect((await syncs()).getByLabelText("Couldn't check the song count")).toBeInTheDocument();
    expect(details().getByText('1 song missing on the device')).toBeInTheDocument();
    expect(details().getByText("The file couldn't be copied")).toBeInTheDocument();
  });

  it('collects new Finder syncs as soon as the page opens', async () => {
    backend.seed({ macOS: true, newSyncs: [makeSyncLogEntry({ device: 'iPad' })] });
    renderApp('/music');
    await waitFor(() => expect(backend.requestsTo('POST', '/music/log/collect')).toHaveLength(1));
  });

  it('offers a retry when the log fails to load', async () => {
    backend.seed({ macOS: true, syncLog: [makeSyncLogEntry()] });
    backend.fail('GET', '/music/log');
    backend.fail('GET', '/music/log');
    const { user } = await openLogs();

    await user.click(await screen.findByRole('button', { name: 'Retry' }));
    expect((await syncs()).getByText('iPhone')).toBeInTheDocument();
  });

  it('keeps the saved syncs when the macOS logs cannot be read', async () => {
    backend.seed({ macOS: true, syncLog: [makeSyncLogEntry()] });
    const { user } = await openLogs();
    await syncs();
    const refresh = screen.getByRole('button', { name: 'Check for new syncs' });
    await waitFor(() => expect(refresh).toBeEnabled());

    backend.fail('POST', '/music/log/collect', 502, "Couldn't read the macOS logs");
    await user.click(refresh);
    expect(await screen.findByText("Couldn't read the macOS logs")).toBeInTheDocument();
    expect((await syncs()).getByText('iPhone')).toBeInTheDocument();
  });

  it('keeps the list and says so when a refresh fails', async () => {
    backend.seed({ macOS: true, syncLog: [makeSyncLogEntry()] });
    const { user } = await openLogs();
    await syncs();
    const refresh = screen.getByRole('button', { name: 'Check for new syncs' });
    await waitFor(() => expect(refresh).toBeEnabled());

    backend.fail('GET', '/music/log', 500, 'The log is locked');
    await user.click(refresh);
    expect(await screen.findByText('The log is locked')).toBeInTheDocument();
    expect((await syncs()).getByText('iPhone')).toBeInTheDocument();
    await waitFor(() => expect(refresh).toBeEnabled());
  });
});

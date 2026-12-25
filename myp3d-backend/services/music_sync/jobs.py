import threading
from pathlib import Path
from typing import Callable, Generic, Optional, TypeVar

from models.music import MusicPlaylistSyncInfo, MusicSyncInfo, MusicSyncStatus
from services.errors import AppError

JobT = TypeVar("JobT", MusicSyncInfo, MusicPlaylistSyncInfo)


class JobSlot(Generic[JobT]):
    def __init__(self, already_running: str, still_running: str) -> None:
        self.lock = threading.Lock()
        self.job: Optional[JobT] = None
        self._already_running = already_running
        self._still_running = still_running

    def _syncing(self) -> bool:
        return self.job is not None and self.job.status == "syncing"

    def finish(self, job: JobT, status: MusicSyncStatus, error: Optional[str] = None) -> None:
        with self.lock:
            job.status = status
            job.error = error

    def run(self, job: JobT, root: Path, run_sync: Callable[[JobT, Path], None]) -> None:
        try:
            run_sync(job, root)
        except Exception as exc:
            self.finish(job, "failed", exc.detail if isinstance(exc, AppError) else "The sync stopped unexpectedly")

    def start(self, job: JobT, root: Path, run_sync: Callable[[JobT, Path], None]) -> JobT:
        with self.lock:
            if self._syncing():
                raise AppError(409, self._already_running)
            self.job = job
        threading.Thread(target=self.run, args=(job, root, run_sync), daemon=True).start()
        return job.model_copy(deep=True)

    def get(self) -> Optional[JobT]:
        with self.lock:
            return self.job.model_copy(deep=True) if self.job is not None else None

    def dismiss(self) -> None:
        with self.lock:
            if self._syncing():
                raise AppError(409, self._still_running)
            self.job = None

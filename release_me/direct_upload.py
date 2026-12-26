"""Programmes sent by the browser straight to Google's storage (see ``upload_bucket.py``).

The website and the bucket meet through the jobs folder: the bucket is mounted as that folder, so a file the browser
sends to ``{job_id}/source.mp4`` appears at the same path here and on the scan's own computer.

1. ``POST /api/uploads`` opens an upload for an episode, or finds the one already open for the same file, and says how
   far it got. Choosing the same file again after a closed tab or a dropped connection therefore carries on.
2. The browser sends the rest to Google.
3. ``POST /api/uploads/{id}/complete`` checks what arrived and prices it, exactly as for any other upload.

An upload left unfinished is cancelled and removed after a day.
"""

from __future__ import annotations

import logging
import shutil
import uuid
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from pathlib import Path
from typing import Annotated

from fastapi import APIRouter, Form, HTTPException

from .accounts import AccountError, User
from .auth import Member
from .config import ALLOWED_VIDEO_EXTENSIONS, Settings
from .db import Database
from .models import Job, utcnow
from .new_jobs import NewJobs, Slot
from .retention import UNSTARTED_HOURS
from .storage import JobStore
from .upload_bucket import BucketError, UploadBucket

log = logging.getLogger(__name__)
UNREACHABLE = "Our storage did not answer. Please try again in a moment."


@dataclass(frozen=True)
class Upload:
    upload_id: str  # becomes the job's id, so the file is where the job expects it from the start
    company_id: str
    episode_id: str
    filename: str
    size: int
    modified: int  # the file's own date, as the browser gives it: tells two versions of one name apart
    session: str
    finishing: bool

    @property
    def object_name(self) -> str:
        return f"{self.upload_id}/source{Path(self.filename).suffix.lower()}"


class UploadStore:
    """Uploads that have been opened and not yet turned into jobs."""

    _COLUMNS = "upload_id, company_id, episode_id, filename, size, modified, session, finishing"

    def __init__(self, db: Database) -> None:
        self._db = db
        with db.write() as conn:
            conn.execute("CREATE TABLE IF NOT EXISTS uploads (upload_id TEXT PRIMARY KEY, company_id TEXT NOT NULL, "
                         "episode_id TEXT NOT NULL, filename TEXT NOT NULL, size INTEGER NOT NULL, "
                         "modified INTEGER NOT NULL, session TEXT NOT NULL, finishing INTEGER NOT NULL, "
                         "touched_at TEXT NOT NULL)")

    def restart(self) -> None:
        """Nothing is being finished when the server has only just started."""
        with self._db.write() as conn:
            conn.execute("UPDATE uploads SET finishing = 0")

    def _select(self, where: str, values: tuple[object, ...]) -> list[Upload]:
        with self._db.read() as conn:
            rows = conn.execute(f"SELECT {self._COLUMNS} FROM uploads WHERE {where}", values).fetchall()  # noqa: S608
        return [Upload(upload_id, company, episode, name, size, modified, session, bool(finishing))
                for upload_id, company, episode, name, size, modified, session, finishing in rows]

    def get(self, upload_id: str, company_id: str | None) -> Upload | None:
        return next(iter(self._select("upload_id = ? AND company_id = ?", (upload_id, company_id))), None)

    def for_episode(self, episode_id: str) -> list[Upload]:
        return self._select("episode_id = ?", (episode_id,))

    def untouched_since(self, moment: datetime) -> list[Upload]:
        return self._select("touched_at < ? AND finishing = 0", (moment.isoformat(),))

    def add(self, upload: Upload) -> None:
        with self._db.write() as conn:
            conn.execute(f"INSERT INTO uploads ({self._COLUMNS}, touched_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",  # noqa: S608
                         (upload.upload_id, upload.company_id, upload.episode_id, upload.filename, upload.size,
                          upload.modified, upload.session, int(upload.finishing), utcnow().isoformat()))

    def touch(self, upload_id: str) -> None:
        with self._db.write() as conn:
            conn.execute("UPDATE uploads SET touched_at = ? WHERE upload_id = ?", (utcnow().isoformat(), upload_id))

    def set_finishing(self, upload_id: str, finishing: bool) -> bool:
        """``False`` when it was already so: of two requests to finish one upload, only one goes ahead."""
        with self._db.write() as conn:
            changed = conn.execute("UPDATE uploads SET finishing = ? WHERE upload_id = ? AND finishing != ?",
                                   (int(finishing), upload_id, int(finishing)))
            return changed.rowcount == 1

    def remove(self, upload_id: str) -> None:
        with self._db.write() as conn:
            conn.execute("DELETE FROM uploads WHERE upload_id = ?", (upload_id,))


class DirectUploads:
    def __init__(self, settings: Settings, store: JobStore, jobs: NewJobs, uploads: UploadStore,
                 bucket: UploadBucket) -> None:
        self._settings = settings
        self._store = store
        self._jobs = jobs
        self._uploads = uploads
        self._bucket = bucket

    def discard(self, upload: Upload) -> None:
        """Cancel an upload and remove anything it left."""
        self._bucket.cancel(upload.session)
        shutil.rmtree(self._store.job_dir(upload.upload_id), ignore_errors=True)
        self._uploads.remove(upload.upload_id)

    def sweep(self, now: datetime | None = None) -> None:
        """Remove uploads nobody has come back to. One that cannot be dealt with does not stop the others."""
        for upload in self._uploads.untouched_since((now or utcnow()) - timedelta(hours=UNSTARTED_HOURS)):
            try:
                self.discard(upload)
                log.info("upload %s was never finished; removed", upload.upload_id)
            except Exception:  # noqa: BLE001 - logged and tried again at the next sweep
                log.exception("upload %s could not be removed", upload.upload_id)

    def unfinished(self, episode_id: str) -> str | None:
        """The name of a file whose upload into this episode has been opened and not finished."""
        return next((upload.filename for upload in self._uploads.for_episode(episode_id)), None)

    def discard_episode(self, episode_id: str) -> None:
        """The episode is being deleted. What cannot be removed now is removed by the next sweeps."""
        for upload in self._uploads.for_episode(episode_id):
            try:
                self.discard(upload)
            except BucketError:
                log.exception("upload %s could not be removed yet", upload.upload_id)

    def open(self, user: User, episode_id: str, filename: str, size: int, modified: int) -> tuple[Upload, int]:
        """The upload for this file in this episode, and how many bytes of it Google already holds."""
        self._jobs.slot(user, episode_id)
        filename = Path(filename).name[:200]
        suffix = Path(filename).suffix.lower()
        if suffix not in ALLOWED_VIDEO_EXTENSIONS:
            raise HTTPException(415, f"Unsupported video type '{suffix}'. "
                                     f"Allowed: {', '.join(sorted(ALLOWED_VIDEO_EXTENSIONS))}")
        if size <= 0:
            raise HTTPException(400, f"Uploaded file '{filename}' is empty")
        if size > self._settings.max_upload_bytes:
            raise HTTPException(413, "File exceeds the maximum upload size")
        for earlier in self._uploads.for_episode(episode_id):
            if earlier.finishing:
                raise HTTPException(409, "An upload for this episode is being checked. Try again in a moment.")
            if (earlier.filename, earlier.size, earlier.modified) == (filename, size, modified):
                received = self._bucket.received(earlier.session, size)
                if received is not None:
                    self._uploads.touch(earlier.upload_id)
                    return earlier, received
            self.discard(earlier)  # another file, or a session Google has ended: one upload to an episode
        upload = Upload(str(uuid.uuid4()), str(user.company_id), episode_id, filename, size, modified, "", False)
        folder = self._store.job_dir(upload.upload_id)
        folder.mkdir(parents=True)  # through the mounted folder, so that the folder exists for the file to appear in
        try:
            session = self._bucket.start(upload.object_name, size, self._settings.base_url)
        except BucketError:
            folder.rmdir()
            raise
        upload = replace(upload, session=session)
        self._uploads.add(upload)
        return upload, 0

    def complete(self, user: User, upload_id: str) -> Job:
        upload = self._uploads.get(upload_id, user.company_id)
        if upload is None:
            job = self._store.get(upload_id)  # asked twice: the answer to the first was lost on the way
            if job is None or job.company_id is None or job.company_id != user.company_id:
                raise HTTPException(404, "Upload not found")
            return job
        if not self._uploads.set_finishing(upload_id, True):
            raise HTTPException(503, "The upload is still being checked.")
        try:
            job = self._finish(user, upload)
        except HTTPException as exc:
            if exc.status_code in (422, 404):  # the file or its episode can never be used
                self.discard(upload)
            raise
        except AccountError:  # the episode has gone, or changed under us
            self.discard(upload)
            raise
        finally:
            self._uploads.set_finishing(upload_id, False)
        self._uploads.remove(upload_id)
        return job

    def _finish(self, user: User, upload: Upload) -> Job:
        slot: Slot = self._jobs.slot(user, upload.episode_id)
        arrived = self._bucket.size_of(upload.object_name)
        if arrived is None:
            raise HTTPException(409, "The upload has not finished.")
        if arrived != upload.size:
            raise HTTPException(422, "What arrived is not the file that was chosen. Please upload it again.")
        source = self._store.jobs_dir / upload.object_name
        if not source.is_file():
            raise HTTPException(503, "The file is still arriving.")
        info = self._jobs.probe(source)
        return self._jobs.add(user, upload.upload_id, source, info, filename=upload.filename, slot=slot)


def router(uploads: DirectUploads) -> APIRouter:
    routes = APIRouter(prefix="/api/uploads")

    @routes.post("")
    def open_upload(user: Member, episode_id: Annotated[str, Form(max_length=40)],
                    filename: Annotated[str, Form(max_length=1000)], size: Annotated[int, Form()],
                    modified: Annotated[int, Form()] = 0) -> dict[str, object]:
        try:
            upload, received = uploads.open(user, episode_id, filename, size, modified)
        except BucketError:
            log.exception("an upload could not be opened")
            raise HTTPException(503, UNREACHABLE) from None
        return {"upload_id": upload.upload_id, "url": upload.session, "received": received}

    @routes.post("/{upload_id}/complete", status_code=201)
    def complete_upload(upload_id: str, user: Member) -> Job:
        try:
            return uploads.complete(user, upload_id)
        except BucketError:
            log.exception("upload %s could not be checked", upload_id)
            raise HTTPException(503, UNREACHABLE) from None

    return routes

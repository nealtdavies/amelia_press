"""Project spaces: a project (a series) holds episodes, and both hold release forms.

A form kept on the project covers every episode, for example the presenter's. A form kept on an episode covers that
episode only. Every lookup asks for the company, so one company can never reach another's work.
"""

from __future__ import annotations

import shutil
import sqlite3
import uuid
from collections.abc import Iterable
from datetime import date, datetime
from pathlib import Path

from pydantic import BaseModel, Field

from .accounts import AccountError, clean_text
from .db import Database
from .formreader import FormDraft
from .listing import ScanLevels
from .matching import normalise_name
from .models import DEFAULT_FOOTAGE_DAYS, FOOTAGE_DAYS, ReleaseRecord, utcnow

MAX_OWN_BRANDS = 20
LIST_SUFFIX = ".names"  # names typed in by hand: there is no file behind them
LIST_FILENAME = "Names typed in"


class Project(BaseModel):
    project_id: str
    company_id: str
    name: str
    own_brands: list[str] = Field(default_factory=list)
    levels: ScanLevels = Field(default_factory=ScanLevels)
    footage_days: int = Field(default=DEFAULT_FOOTAGE_DAYS, ge=FOOTAGE_DAYS[0], le=FOOTAGE_DAYS[-1])
    created_at: datetime = Field(default_factory=utcnow)


class Episode(BaseModel):
    episode_id: str
    project_id: str
    title: str
    transmission_date: date | None = None
    job_id: str | None = None
    created_at: datetime = Field(default_factory=utcnow)


class ReleaseFile(BaseModel):
    """An uploaded spreadsheet of releases, one signed form, or the names typed in by hand (``LIST_SUFFIX``).
    A form counts only once a person has confirmed it."""

    file_id: str
    project_id: str
    episode_id: str | None = None  # None: it covers the whole series
    filename: str
    suffix: str
    uploaded_by: str
    uploaded_at: datetime = Field(default_factory=utcnow)
    records: list[ReleaseRecord] = Field(default_factory=list)
    draft: FormDraft | None = None  # what was read from a form, until it is confirmed
    confirmed_by: str | None = None


def parse_brands(text: str) -> list[str]:
    brands = [clean_text(b, "a shorter company name", 80) for b in text.split(",") if b.strip()]
    if len(brands) > MAX_OWN_BRANDS:
        raise AccountError(f"List at most {MAX_OWN_BRANDS} companies.", 422)
    return brands


def combine_releases(files: Iterable[ReleaseFile]) -> list[ReleaseRecord]:
    """Every confirmed release. The same release in two files counts once; two different ones that share a number
    are both kept, the second with a new number. A typed name adds nothing once there is a form for that person."""
    combined: dict[str, ReleaseRecord] = {}
    held: set[str] = set()
    for file in sorted(files, key=lambda f: f.suffix == LIST_SUFFIX):  # typed names last
        typed = file.suffix == LIST_SUFFIX
        for record in file.records:
            person = normalise_name(record.full_name) if record.release_type == "contributor" else ""
            if typed and person in held:
                continue
            held.add(person)
            number, n = record.release_id, 1
            while (number in combined
                   and combined[number].model_copy(update={"release_id": record.release_id}) != record):
                n += 1
                number = f"{record.release_id}-{n}"
            combined.setdefault(number, record.model_copy(update={"release_id": number}))
    return list(combined.values())


class ProjectStore:
    def __init__(self, db: Database, data_dir: Path) -> None:
        self._db = db
        self._dir = data_dir / "projects"
        with db.write() as conn:
            conn.execute("CREATE TABLE IF NOT EXISTS projects (project_id TEXT PRIMARY KEY, company_id TEXT NOT NULL, "
                         "name_key TEXT NOT NULL, body TEXT NOT NULL, UNIQUE (company_id, name_key))")
            conn.execute("CREATE TABLE IF NOT EXISTS episodes (episode_id TEXT PRIMARY KEY, project_id TEXT NOT NULL, "
                         "body TEXT NOT NULL)")
            conn.execute("CREATE TABLE IF NOT EXISTS release_files (file_id TEXT PRIMARY KEY, "
                         "project_id TEXT NOT NULL, "
                         "body TEXT NOT NULL)")

    # ---- projects
    def create(self, company_id: str, name: str, own_brands: list[str]) -> Project:
        project = Project(project_id=str(uuid.uuid4()), company_id=company_id,
                          name=clean_text(name, "the project's name"), own_brands=own_brands)
        try:
            with self._db.write() as conn:
                conn.execute("INSERT INTO projects VALUES (?, ?, ?, ?)",
                             (project.project_id, company_id, project.name.casefold(), project.model_dump_json()))
        except sqlite3.IntegrityError:
            raise AccountError(f"You already have a project called {project.name}.") from None
        return project

    def projects(self, company_id: str) -> list[Project]:
        with self._db.read() as conn:
            rows = conn.execute("SELECT body FROM projects WHERE company_id = ?", (company_id,)).fetchall()
        return sorted((Project.model_validate_json(r[0]) for r in rows), key=lambda p: p.created_at, reverse=True)

    def project(self, project_id: str, company_id: str | None) -> Project:
        with self._db.read() as conn:
            row = conn.execute("SELECT body FROM projects WHERE project_id = ? AND company_id = ?",
                               (project_id, company_id)).fetchone()
        if row is None:
            raise AccountError("Project not found.", 404)
        return Project.model_validate_json(row[0])

    def change(self, project: Project, levels: ScanLevels, own_brands: list[str], footage_days: int) -> Project:
        changed = project.model_copy(update={"levels": levels, "own_brands": own_brands,
                                             "footage_days": footage_days})
        with self._db.write() as conn:
            conn.execute("UPDATE projects SET body = ? WHERE project_id = ?",
                         (changed.model_dump_json(), project.project_id))
        return changed

    def levels_for_episode(self, episode_id: str | None) -> ScanLevels:
        """For the review, which has already checked who is asking."""
        with self._db.read() as conn:
            row = conn.execute("SELECT p.body FROM projects p JOIN episodes e ON e.project_id = p.project_id "
                               "WHERE e.episode_id = ?", (episode_id,)).fetchone()
        return Project.model_validate_json(row[0]).levels if row else ScanLevels()

    # ---- episodes
    def add_episode(self, project: Project, title: str, transmission_date: date | None) -> Episode:
        episode = Episode(episode_id=str(uuid.uuid4()), project_id=project.project_id,
                          title=clean_text(title, "the episode's title"), transmission_date=transmission_date)
        with self._db.write() as conn:
            conn.execute("INSERT INTO episodes VALUES (?, ?, ?)",
                         (episode.episode_id, project.project_id, episode.model_dump_json()))
        return episode

    def episodes(self, project: Project) -> list[Episode]:
        with self._db.read() as conn:
            rows = conn.execute("SELECT body FROM episodes WHERE project_id = ?", (project.project_id,)).fetchall()
        return sorted((Episode.model_validate_json(r[0]) for r in rows), key=lambda e: e.created_at)

    def episode(self, episode_id: str, company_id: str | None) -> tuple[Project, Episode]:
        with self._db.read() as conn:
            row = conn.execute("SELECT p.body, e.body FROM episodes e JOIN projects p ON p.project_id = e.project_id "
                               "WHERE e.episode_id = ? AND p.company_id = ?", (episode_id, company_id)).fetchone()
        if row is None:
            raise AccountError("Episode not found.", 404)
        return Project.model_validate_json(row[0]), Episode.model_validate_json(row[1])

    def attach_job(self, episode_id: str, expected: str | None, job_id: str) -> None:
        """Put a new upload in the episode, unless another one arrived since ``expected`` was read."""
        with self._db.write() as conn:
            row = conn.execute("SELECT body FROM episodes WHERE episode_id = ?", (episode_id,)).fetchone()
            episode = Episode.model_validate_json(row[0]) if row else None
            if episode is None or episode.job_id != expected:
                raise AccountError("Someone else changed this episode while your video was uploading.")
            conn.execute("UPDATE episodes SET body = ? WHERE episode_id = ?",
                         (episode.model_copy(update={"job_id": job_id}).model_dump_json(), episode_id))

    def delete_episode(self, episode: Episode) -> None:
        for file in self.files(episode.project_id, episode.episode_id):
            self.delete_file(file)
        with self._db.write() as conn:
            conn.execute("DELETE FROM episodes WHERE episode_id = ?", (episode.episode_id,))

    def delete_project(self, project: Project) -> None:
        """An empty project. Its episodes are deleted first, by whoever asks for this."""
        if self.episodes(project):
            raise AccountError("Delete the episodes first.")
        with self._db.write() as conn:
            conn.execute("DELETE FROM release_files WHERE project_id = ?", (project.project_id,))
            conn.execute("DELETE FROM projects WHERE project_id = ?", (project.project_id,))
        shutil.rmtree(self._dir / project.project_id, ignore_errors=True)

    # ---- release forms
    def file_path(self, file: ReleaseFile) -> Path:
        return self._dir / file.project_id / f"{file.file_id}{file.suffix}"

    def photo_path(self, file: ReleaseFile) -> Path:
        """The face cut from a form, or added with it. It may not exist."""
        return self._dir / file.project_id / f"{file.file_id}.photo.jpg"

    def _with_photo(self, file: ReleaseFile) -> ReleaseFile:
        """The file with its contributor pointed at their photo, for the scan to match faces against."""
        photo = self.photo_path(file)
        if not photo.is_file():
            return file
        return file.model_copy(update={"records": [
            r.model_copy(update={"reference_image": str(photo)}) if r.release_type == "contributor" else r
            for r in file.records]})

    def save_file(self, file: ReleaseFile) -> ReleaseFile:
        with self._db.write() as conn:
            conn.execute("INSERT INTO release_files VALUES (?, ?, ?) ON CONFLICT(file_id) DO UPDATE SET "
                         "body = excluded.body", (file.file_id, file.project_id, file.model_dump_json()))
        return file

    def files(self, project_id: str, episode_id: str | None) -> list[ReleaseFile]:
        """The files of one episode, or with ``None`` those that cover the series."""
        with self._db.read() as conn:
            rows = conn.execute("SELECT body FROM release_files WHERE project_id = ?", (project_id,)).fetchall()
        found = [ReleaseFile.model_validate_json(r[0]) for r in rows]
        return sorted((f for f in found if f.episode_id == episode_id), key=lambda f: f.uploaded_at)

    def name_list(self, project_id: str, episode_id: str | None, user_name: str) -> ReleaseFile:
        """The names typed in for one episode, or for the series: the list there is, or a new empty one."""
        found = next((f for f in self.files(project_id, episode_id) if f.suffix == LIST_SUFFIX), None)
        return found or ReleaseFile(file_id=str(uuid.uuid4()), project_id=project_id, episode_id=episode_id,
                                    filename=LIST_FILENAME, suffix=LIST_SUFFIX, uploaded_by=user_name,
                                    confirmed_by=user_name)

    def file(self, file_id: str, company_id: str | None) -> tuple[Project, ReleaseFile]:
        with self._db.read() as conn:
            row = conn.execute("SELECT p.body, f.body FROM release_files f JOIN projects p ON "
                               "p.project_id = f.project_id WHERE f.file_id = ? AND p.company_id = ?",
                               (file_id, company_id)).fetchone()
        if row is None:
            raise AccountError("Form not found.", 404)
        return Project.model_validate_json(row[0]), ReleaseFile.model_validate_json(row[1])

    def delete_file(self, file: ReleaseFile) -> None:
        with self._db.write() as conn:
            conn.execute("DELETE FROM release_files WHERE file_id = ?", (file.file_id,))
        self.file_path(file).unlink(missing_ok=True)
        self.photo_path(file).unlink(missing_ok=True)

    def releases_for(self, project_id: str, episode_id: str) -> list[ReleaseRecord]:
        files = [*self.files(project_id, None), *self.files(project_id, episode_id)]
        return combine_releases([self._with_photo(f) for f in files])

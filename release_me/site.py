"""The pages people use: projects, episodes, release forms and the team.

Each button is an ordinary form that posts and comes back to the page, so everything but the video upload works
without JavaScript. The company check is in the stores: a project, episode or form that belongs to someone else is
"not found".
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Callable
from datetime import date
from pathlib import Path
from typing import Annotated, Any

from fastapi import APIRouter, File, Form, UploadFile
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse, Response

from .accounts import INVITE_DAYS, AccountError, AccountStore, Role, User, clean_text
from .auth import Member, SignedIn
from .billing import may_start_a_company, scan_price_pence
from .config import ALLOWED_RELEASE_EXTENSIONS, Settings
from .direct_upload import DirectUploads
from .formreader import FORM_EXTENSIONS, page_count, page_picture, page_pictures, read_form
from .legal import AcceptanceStore, Legal, require_tick
from .listing import LEVEL_CHOICES, Level, ScanLevels
from .models import FOOTAGE_DAYS, Job, JobStatus, ReleaseRecord
from .naming import NameListError, parse_names
from .pages import render_page
from .photos import PhotoError, largest_portrait, single_portrait
from .projects import LIST_SUFFIX, Episode, Project, ProjectStore, ReleaseFile, parse_brands
from .providers.base import ProviderSet
from .releases import ReleaseParseError, parse_releases
from .retention import footage_note
from .review import ReviewStore
from .standing import Standing, standing
from .storage import JobStore
from .uploads import MAX_FORM_BYTES, extension, save_upload

log = logging.getLogger(__name__)

PHOTO_EXTENSIONS = frozenset({".jpg", ".jpeg", ".png"})
RELEASE_TYPES = {"contributor": "Person", "location": "Location", "material": "Artwork, logo or archive",
                 "music": "Music"}
BUSY = (JobStatus.QUEUED, JobStatus.PROCESSING)
FormText = Annotated[str, Form(max_length=2000)]
NameText = Annotated[str, Form(max_length=60_000)]
_MEDIA = {".pdf": "application/pdf", ".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg",
          ".csv": "text/plain; charset=utf-8", ".json": "text/plain; charset=utf-8"}


def _day(value: str) -> date | None:
    try:
        return date.fromisoformat(value) if value.strip() else None
    except ValueError:
        raise AccountError("Enter the transmission date as a date.", 422) from None


def _back(path: str) -> RedirectResponse:
    return RedirectResponse(path, 303)


def site_router(settings: Settings, jobs: JobStore, accounts: AccountStore, projects: ProjectStore,
                reviews: ReviewStore, providers: ProviderSet,
                queue_position: Callable[[str], int | None], legal: Legal,
                acceptances: AcceptanceStore, direct: DirectUploads | None) -> APIRouter:
    router = APIRouter(default_response_class=HTMLResponse)

    def page(template: str, user: User, title: str, active: str = "projects", **values: Any) -> str:
        company = accounts.company(user.company_id) if user.company_id else None
        return render_page(template, title=title, user=user, company=company, active=active,
                           can_sign_out=settings.auth_mode != "dev", **values)

    def job_of(episode: Episode) -> Job | None:
        return jobs.get(episode.job_id) if episode.job_id else None

    def standing_of(job: Job | None) -> Standing:
        report = jobs.load_report(job.job_id) if job is not None and job.status is JobStatus.COMPLETE else None
        if report is None:
            return standing(job)
        return standing(job, reviews.effective(report), reviews.state(report))

    def owner(user: User) -> User:
        if user.role is not Role.OWNER:
            raise AccountError("Only the owner of your company can do this.", 403)
        return user

    def check_open_to(user: User) -> None:
        if not may_start_a_company(settings, user.email, user.email_verified):
            raise AccountError("Release Me is not open to new companies yet: card payments are still being set up. "
                               "If a colleague already uses it, ask them for an invitation link.", 403)

    # ---- joining: signed in, not yet in a company
    @router.get("/welcome")
    def welcome(user: SignedIn) -> Response:
        if user.company_id is not None:
            return _back("/")
        check_open_to(user)
        return HTMLResponse(page("welcome.html", user, "Welcome", free_minutes=settings.free_test_minutes))

    def agreed(user_id: str) -> Response:
        """The tick given with a company's name or an invitation, kept against the company just joined."""
        user = accounts.user(user_id)
        if user is not None:
            acceptances.record(user, legal.agreement)
        return _back("/")

    @router.post("/welcome")
    def name_company(user: SignedIn, company: FormText, agree: FormText = "") -> Response:
        check_open_to(user)
        require_tick(agree)
        accounts.create_company(user.user_id, company)
        return agreed(user.user_id)

    @router.get("/join/{token}")
    def invitation(token: str, user: SignedIn) -> str:
        return page("join.html", user, "Invitation", invited_to=accounts.invited_company(token), token=token)

    @router.post("/join/{token}")
    def join(token: str, user: SignedIn, agree: FormText = "") -> Response:
        require_tick(agree)
        acceptances.record(accounts.accept_invite(user.user_id, token), legal.agreement)
        return _back("/")

    # ---- the team
    def team_page(user: User, invite_url: str | None = None) -> str:
        return page("team.html", user, "Team", active="team", members=accounts.members(user.company_id or ""),
                    is_owner=user.role is Role.OWNER, invite_url=invite_url, invite_days=INVITE_DAYS)

    @router.get("/team")
    def team(user: Member) -> str:
        return team_page(user)

    @router.post("/team/invitations")
    def invite(user: Member) -> str:
        return team_page(user, f"{settings.base_url}/join/{accounts.invite(user)}")

    @router.post("/team/{user_id}/remove")
    def remove(user_id: str, user: Member) -> Response:
        accounts.remove_member(user, user_id)
        return _back("/team")

    # ---- projects
    @router.get("/")
    def home(user: Member) -> str:
        rows = []
        for project in projects.projects(user.company_id or ""):
            found = [job_of(e) for e in projects.episodes(project)]
            rows.append({"project": project, "episodes": len(found),
                         "ready": sum(j is not None and j.status is JobStatus.COMPLETE for j in found)})
        return page("projects.html", user, "Projects", rows=rows, free_minutes=settings.free_test_minutes,
                    free_test=settings.free_test_minutes > 0 and accounts.free_test_available(user))

    @router.post("/projects")
    def add_project(user: Member, name: FormText, own_brands: FormText = "") -> Response:
        project = projects.create(user.company_id or "", name, parse_brands(own_brands))
        return _back(f"/projects/{project.project_id}")

    @router.get("/projects/{project_id}")
    def project_page(project_id: str, user: Member) -> str:
        project = projects.project(project_id, user.company_id)
        episodes = [(e, job := job_of(e), standing_of(job)) for e in projects.episodes(project)]
        upcoming = [e.transmission_date for e, _, now in episodes
                    if not now.signed_off and e.transmission_date and e.transmission_date >= date.today()]
        rows = [{"episode": e, "job": job, "standing": now} for e, job, now in episodes]
        return page("project.html", user, project.name, project=project, rows=rows, choices=LEVEL_CHOICES,
                    footage_choices=FOOTAGE_DAYS,
                    files=projects.files(project_id, None), forms_url=f"/projects/{project_id}/forms",
                    any_ready=any(job is not None and job.status is JobStatus.COMPLETE for _, job, _ in episodes),
                    direct=direct is not None,
                    waiting=sum(now.needs_you for _, _, now in episodes), next_day=min(upcoming, default=None))

    @router.post("/projects/{project_id}/settings")
    def change_settings(project_id: str, user: Member, logos: Annotated[Level, Form()],
                        people: Annotated[Level, Form()], places: Annotated[Level, Form()],
                        footage_days: Annotated[int, Form(ge=FOOTAGE_DAYS[0], le=FOOTAGE_DAYS[-1])],
                        own_brands: FormText = "") -> Response:
        projects.change(projects.project(project_id, user.company_id),
                        ScanLevels(logos=logos, people=people, places=places), parse_brands(own_brands), footage_days)
        return _back(f"/projects/{project_id}")

    @router.post("/projects/{project_id}/delete")
    def delete_project(project_id: str, user: Member) -> Response:
        projects.delete_project(projects.project(project_id, owner(user).company_id))
        return _back("/")

    # ---- episodes
    @router.post("/projects/{project_id}/episodes")
    def add_episode(project_id: str, user: Member, title: FormText, transmission_date: FormText = "") -> Response:
        project = projects.project(project_id, user.company_id)
        return _back(f"/episodes/{projects.add_episode(project, title, _day(transmission_date)).episode_id}")

    @router.get("/episodes/{episode_id}")
    def episode_page(episode_id: str, user: Member) -> str:
        project, episode = projects.episode(episode_id, user.company_id)
        job = job_of(episode)
        prices = None
        if job is not None and job.status is JobStatus.AWAITING_PAYMENT:
            prices = [scan_price_pence(settings, job.duration_s or 0.0, facts) for facts in (False, True)]
        ahead = queue_position(job.job_id) if job is not None and job.status is JobStatus.QUEUED else None
        return page("episode.html", user, episode.title, project=project, episode=episode, job=job, ahead=ahead,
                    footage=footage_note(job) if job is not None else None,
                    prices=prices, fact_checking=providers.facts is not None,
                    standing=standing_of(job), busy=job is not None and job.status in BUSY,
                    can_upload=job is None or job.status in (JobStatus.AWAITING_PAYMENT, JobStatus.FAILED),
                    direct=direct is not None, unfinished=direct.unfinished(episode_id) if direct else None,
                    files=projects.files(project.project_id, episode_id), forms_url=f"/episodes/{episode_id}/forms",
                    series_files=projects.files(project.project_id, None))

    @router.post("/episodes/{episode_id}/delete")
    def delete_episode(episode_id: str, user: Member) -> Response:
        project, episode = projects.episode(episode_id, owner(user).company_id)
        job = job_of(episode)
        if job is not None and job.status in BUSY:
            raise AccountError("Wait for the scan to finish before deleting this episode.")
        projects.delete_episode(episode)
        if job is not None:
            jobs.delete(job.job_id)
        if direct is not None:
            direct.discard_episode(episode_id)
        return _back(f"/projects/{project.project_id}")

    # ---- release forms
    async def take_file(user: User, project: Project, episode_id: str | None, upload: UploadFile) -> ReleaseFile:
        suffix = extension(upload, FORM_EXTENSIONS | ALLOWED_RELEASE_EXTENSIONS, "form")
        file = ReleaseFile(file_id=str(uuid.uuid4()), project_id=project.project_id, episode_id=episode_id,
                           filename=Path(upload.filename or "form").name[:120], suffix=suffix, uploaded_by=user.name)
        path = projects.file_path(file)
        path.parent.mkdir(parents=True, exist_ok=True)
        try:
            await save_upload(upload, path, MAX_FORM_BYTES)
            if suffix in ALLOWED_RELEASE_EXTENSIONS:
                file.records, file.confirmed_by = await run_in_threadpool(parse_releases, path), user.name
            else:
                file.draft = await run_in_threadpool(read_form, path, providers.read_page)
                await run_in_threadpool(keep_form_photo, file)
            return projects.save_file(file)
        except ReleaseParseError as exc:
            path.unlink(missing_ok=True)
            raise AccountError(f"{file.filename} could not be used: {exc}", 422) from exc
        except BaseException:
            path.unlink(missing_ok=True)
            projects.photo_path(file).unlink(missing_ok=True)
            raise

    def keep_form_photo(file: ReleaseFile) -> None:
        """Cut out the photo on a form, if it has one. Filing the form does not depend on it."""
        if providers.find_faces is None:
            return
        try:
            photo = largest_portrait(page_pictures(projects.file_path(file)), providers.find_faces)
        except Exception as exc:  # noqa: BLE001 - an odd file must not stop someone filing a form
            log.warning("a release form could not be searched for a photo: %s", type(exc).__name__)
            return
        if photo:
            projects.photo_path(file).write_bytes(photo)

    async def new_photo(upload: UploadFile) -> bytes:
        """A photo added on the confirm page: checked, and reduced to the person's face."""
        extension(upload, PHOTO_EXTENSIONS, "photo")
        if providers.find_faces is None:
            raise AccountError("Photos cannot be used on this server: face finding is not switched on.", 422)
        data = await upload.read(MAX_FORM_BYTES + 1)
        if len(data) > MAX_FORM_BYTES:
            raise AccountError("That photo is too big to upload.", 413)
        try:
            return await run_in_threadpool(single_portrait, data, providers.find_faces)
        except PhotoError as exc:
            raise AccountError(str(exc), 422) from exc

    def after_forms(taken: list[ReleaseFile], page_url: str) -> RedirectResponse:
        to_check = next((f for f in taken if f.draft is not None), None)
        return _back(f"/forms/{to_check.file_id}" if to_check else page_url)

    @router.post("/projects/{project_id}/forms")
    async def add_series_forms(project_id: str, user: Member, forms: list[UploadFile] = File(...)) -> Response:
        project = projects.project(project_id, user.company_id)
        return after_forms([await take_file(user, project, None, f) for f in forms], f"/projects/{project_id}")

    @router.post("/episodes/{episode_id}/forms")
    async def add_episode_forms(episode_id: str, user: Member, forms: list[UploadFile] = File(...)) -> Response:
        project, _ = projects.episode(episode_id, user.company_id)
        return after_forms([await take_file(user, project, episode_id, f) for f in forms], f"/episodes/{episode_id}")

    def add_names(user: User, project: Project, episode_id: str | None, typed: str) -> None:
        names = projects.name_list(project.project_id, episode_id, user.name)
        try:
            names.records = parse_names(typed, names.file_id, names.records)
        except NameListError as exc:
            raise AccountError(str(exc), 422) from exc
        projects.save_file(names)

    @router.post("/projects/{project_id}/names")
    def add_series_names(project_id: str, user: Member, names: NameText) -> Response:
        add_names(user, projects.project(project_id, user.company_id), None, names)
        return _back(f"/projects/{project_id}#forms")

    @router.post("/episodes/{episode_id}/names")
    def add_episode_names(episode_id: str, user: Member, names: NameText) -> Response:
        add_names(user, projects.episode(episode_id, user.company_id)[0], episode_id, names)
        return _back(f"/episodes/{episode_id}#forms")

    @router.post("/forms/{file_id}/names/{release_id}/delete")
    def delete_name(file_id: str, release_id: str, user: Member) -> Response:
        _, file = projects.file(file_id, user.company_id)
        if file.suffix != LIST_SUFFIX:
            raise AccountError("This cannot be changed here.", 422)
        file.records = [r for r in file.records if r.release_id != release_id]
        if file.records:
            projects.save_file(file)
            return _back(f"/forms/{file_id}")
        projects.delete_file(file)
        return _back(home_of(file))

    def home_of(file: ReleaseFile) -> str:
        return f"/episodes/{file.episode_id}" if file.episode_id else f"/projects/{file.project_id}"

    @router.get("/forms/{file_id}")
    def form_page(file_id: str, user: Member) -> str:
        project, file = projects.file(file_id, user.company_id)
        return page("form.html", user, file.filename, project=project, file=file, back=home_of(file),
                    types=RELEASE_TYPES, is_form=(is_form := file.suffix in FORM_EXTENSIONS),
                    is_list=file.suffix == LIST_SUFFIX, has_photo=projects.photo_path(file).is_file(),
                    photos_on=providers.find_faces is not None,
                    pages=page_count(projects.file_path(file)) if is_form else 0,
                    record=file.records[0] if file.records else None)

    @router.get("/forms/{file_id}/pages/{number}")
    def form_picture(file_id: str, number: int, user: Member) -> Response:
        _, file = projects.file(file_id, user.company_id)
        path = projects.file_path(file)
        shown = file.suffix in FORM_EXTENSIONS and 1 <= number <= page_count(path)
        if not shown or not (picture := page_picture(path, number)):
            raise AccountError("That page cannot be shown.", 404)
        return Response(picture, media_type="image/jpeg", headers={"Cache-Control": "private, max-age=300"})

    @router.get("/forms/{file_id}/photo")
    def form_photo(file_id: str, user: Member) -> FileResponse:
        _, file = projects.file(file_id, user.company_id)
        if not projects.photo_path(file).is_file():
            raise AccountError("There is no photo with this form.", 404)
        return FileResponse(projects.photo_path(file), media_type="image/jpeg",
                            headers={"Cache-Control": "private, no-cache"})

    @router.get("/forms/{file_id}/original")
    def original(file_id: str, user: Member) -> FileResponse:
        _, file = projects.file(file_id, user.company_id)
        if file.suffix not in _MEDIA:
            raise AccountError("These names were typed in, so there is no file to open.", 404)
        # An uploaded file is not to be trusted: the type comes from our own list and browsers may not guess another.
        return FileResponse(projects.file_path(file), media_type=_MEDIA[file.suffix], filename=file.filename,
                            content_disposition_type="inline",
                            headers={"Content-Security-Policy": "frame-ancestors 'self'"})

    @router.post("/forms/{file_id}")
    async def confirm_form(
            file_id: str, user: Member, name: FormText, release_type: Annotated[str, Form()],
            profession: FormText = "", age: FormText = "", guardian: FormText = "",
            is_minor: Annotated[bool, Form()] = False, signed: Annotated[bool, Form()] = False,
            drop_photo: Annotated[bool, Form()] = False, photo: UploadFile | None = File(None)) -> Response:
        _, file = projects.file(file_id, user.company_id)
        if file.suffix not in FORM_EXTENSIONS or release_type not in RELEASE_TYPES:
            raise AccountError("This cannot be changed here.", 422)
        if age.strip() and not (age.strip().isdecimal() and int(age) <= 120):
            raise AccountError("Enter the age as a whole number, or leave it empty.", 422)
        person = release_type == "contributor"
        years = int(age) if age.strip() and person else None
        record = ReleaseRecord(
            release_id=f"F-{file.file_id[:8]}", full_name=clean_text(name, "the name on the form", 120),
            release_type=release_type, signed=signed, age=years,
            profession=" ".join(profession.split())[:120] or None if person else None,
            is_minor=person and (is_minor or (years is not None and years < 18)),
            consent_by=" ".join(guardian.split())[:120] or None if person else None)
        if person and photo is not None and photo.filename:
            projects.photo_path(file).write_bytes(await new_photo(photo))
        elif drop_photo:
            projects.photo_path(file).unlink(missing_ok=True)
        projects.save_file(file.model_copy(update={"records": [record], "draft": None, "confirmed_by": user.name}))
        waiting = next((f for f in projects.files(file.project_id, file.episode_id) if f.draft is not None), None)
        return _back(f"/forms/{waiting.file_id}" if waiting else home_of(file))

    @router.post("/forms/{file_id}/delete")
    def delete_form(file_id: str, user: Member) -> Response:
        _, file = projects.file(file_id, user.company_id)
        projects.delete_file(file)
        return _back(home_of(file))

    @router.get("/favicon.ico", include_in_schema=False)
    def favicon() -> Response:
        return Response(status_code=204)

    return router

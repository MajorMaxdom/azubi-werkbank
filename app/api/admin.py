"""Admin pages. Catalogs and overview: Fachbetreuer and coordinators; user
administration and assignment: coordinators (see ``app.auth.may_admin``)."""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Annotated

from fastapi import APIRouter, BackgroundTasks, Depends, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response

from app.access import may_view, may_view_entry
from app.api.account import data_zip_response
from app.api.common import render
from app.api.pages import task_rows
from app.auth import (
    Identity,
    is_valid_username,
    require_admin,
    require_trainer,
    suggest_username,
    verify_form,
)
from app.csv_export import build_csv, csv_response
from app.i18n import Translator
from app.loader import CatalogError, Entry
from app.mail import notify
from app.models.catalog import ID_PATTERN
from app.models.users import EMAIL_PATTERN, User
from app.progress import CorruptProgress, needs_check
from app.renderer import german_date, local_now
from app.theme import contrast_warnings

router = APIRouter(prefix="/admin", dependencies=[Depends(require_trainer)])

_ID_RE = re.compile(ID_PATTERN)
Admin = Annotated[Identity, Depends(require_admin)]
ADMIN = [Depends(require_admin)]
ADMIN_FORM = [Depends(require_admin), Depends(verify_form)]
ROLES = ("coordinator", "trainer", "apprentice")

_PATTERN_FIELDS = {"id": "id", "duration": "duration", "version": "version"}


def localize_error(error: CatalogError, t: Translator) -> str:
    """German message for a catalog error; the key path stays English."""
    ctx = dict(error.ctx)
    try:
        if error.type == "string_pattern_mismatch":
            return t(f"errors.string_pattern_mismatch.{_pattern_kind(error)}")
        if error.type == "duplicate_id":
            kind = ctx.get("kind", "")
            ctx["kind"] = t(f"errors.kind.{kind}") if kind else ""
        if error.type in ("parse_error", "read_error"):
            ctx["message"] = error.message
        return t(f"errors.{error.type}", **ctx)
    except (KeyError, IndexError, ValueError):
        return t("errors.generic", message=error.message)


def _pattern_kind(error: CatalogError) -> str:
    if "stylesheet" in error.loc:
        return "color"
    last = next((p for p in reversed(error.loc) if isinstance(p, str)), "")
    return _PATTERN_FIELDS.get(last, "other")


@dataclass
class CatalogRow:
    entry: Entry
    status: str  # ok | error | stale
    status_label: str
    errors: list[tuple[CatalogError, str]]
    warnings: list[str]
    owner_name: str = ""
    changed_at: datetime | None = None
    remind: bool = False


def build_rows(entries: list[Entry], t: Translator) -> list[CatalogRow]:
    rows = []
    for entry in entries:
        errors = [(e, localize_error(e, t)) for e in entry.all_errors]
        if not errors:
            status = "ok"
        elif entry.catalog is not None and entry.conflict is None:
            status = "stale"
        else:
            status = "error"
        warnings = []
        if entry.catalog is not None:
            for w in contrast_warnings(entry.catalog.workbook.stylesheet):
                warnings.append(
                    t(
                        "admin.catalogs.contrast",
                        ratio=f"{w.ratio:.2f}".replace(".", ","),
                        foreground=w.foreground,
                        background=w.background,
                    )
                )
        label = {
            "ok": t("admin.catalogs.status_ok"),
            "stale": t("admin.catalogs.status_stale"),
            "error": t("admin.catalogs.status_error"),
        }[status]
        rows.append(CatalogRow(entry, status, label, errors, warnings))
    return rows


@router.get("/catalogs", response_class=HTMLResponse)
def catalogs(request: Request, reminded: bool = False) -> HTMLResponse:
    state = request.app.state
    identity = require_trainer(request)
    entries = [e for e in state.registry.entries() if may_view_entry(request, identity, e)]
    rows = build_rows(entries, state.translator)
    for row in rows:
        if row.entry.path.exists():
            row.changed_at = datetime.fromtimestamp(row.entry.path.stat().st_mtime, UTC)
        if row.entry.catalog:
            staff = [
                state.users.get(n) for n in state.users.staff_for(row.entry.catalog.workbook.id)
            ]
            row.owner_name = ", ".join(u.name for u in staff)
            row.remind = bool(
                identity.can_admin and state.mailer.enabled and any(u.email for u in staff)
            )
    return render(request, "admin_catalogs.html", rows=rows, reminded=reminded)


@router.post("/catalogs/{workbook_id}/remind", dependencies=ADMIN_FORM)
def remind_owner(request: Request, workbook_id: str, background: BackgroundTasks):
    """Ask the workbook's Fachbetreuer to check that it is up to date."""
    catalog = request.app.state.registry.get(workbook_id)
    staff = request.app.state.users.staff_for(workbook_id) if catalog else []
    if not staff:
        raise HTTPException(status_code=404)
    notify(
        request,
        background,
        staff,
        "reminder",
        f"/admin/editor/{workbook_id}",
        workbook=catalog.workbook.title,
    )
    return RedirectResponse("/admin/catalogs?reminded=1", status_code=303, background=background)


# --------------------------------------------------------------------------- users


@dataclass
class UserRow:
    username: str
    user: User
    status: str
    status_label: str
    warnings: list[str]


def user_warnings(request: Request, user: User) -> list[str]:
    """Entries in ``users.yaml`` pointing to workbooks that do not exist."""
    t = request.app.state.translator
    catalogs = request.app.state.registry.catalogs()
    entered = user.manages if user.is_staff else user.workbooks or []
    return [t("admin.users.warn_workbook", workbook=w) for w in entered if w not in catalogs]


def unsupervised_workbooks(request: Request) -> list[str]:
    """Titles of workbooks that have apprentices but no Fachbetreuer."""
    state = request.app.state
    return [
        catalog.workbook.title
        for wid, catalog in state.registry.catalogs().items()
        if _active_apprentices(request, wid) and not state.users.staff_for(wid)
    ]


USER_STATUS_KEYS = {
    "active": "admin.users.status_active",
    "invited": "admin.users.status_invited",
    "invite_expired": "admin.users.status_invite_expired",
    "no_access": "admin.users.status_no_access",
    "inactive": "admin.users.status_inactive",
}


def user_rows(request: Request) -> list[UserRow]:
    accounts = request.app.state.accounts
    t = request.app.state.translator
    rows = []
    for username, user in sorted(request.app.state.users.all().items()):
        status = accounts.status(username)
        rows.append(
            UserRow(
                username=username,
                user=user,
                status=status,
                status_label=t(USER_STATUS_KEYS[status]),
                warnings=user_warnings(request, user),
            )
        )
    return rows


def redirect_to_users(request: Request, **notice) -> RedirectResponse:
    """Answer a form POST with a redirect, so reloading never submits it again.

    ``notice`` (invite link or deletion) is kept in memory and shown once.
    """
    request.app.state.user_notices[request.state.identity.username] = notice
    return RedirectResponse("/admin/users", status_code=303)


def page(request: Request, status_code: int = 200, **context) -> HTMLResponse:
    defaults = {"form": {"name": "", "username": "", "role": "apprentice", "workbooks": []},
                "error": None, "invite": None, "deleted": None}  # fmt: skip
    defaults.update(context)
    return render(
        request,
        "admin_users.html",
        status_code=status_code,
        rows=user_rows(request),
        users_error=request.app.state.users.error,
        catalogs=request.app.state.registry.catalogs(),
        unsupervised=unsupervised_workbooks(request),
        **defaults,
    )


@router.get("/users", dependencies=ADMIN, response_class=HTMLResponse)
def list_users(request: Request) -> HTMLResponse:
    notice = request.app.state.user_notices.pop(request.state.identity.username, {})
    return page(request, **notice)


@router.post("/users", dependencies=ADMIN_FORM, response_class=HTMLResponse)
def create_user(
    request: Request,
    name: Annotated[str, Form(max_length=200)] = "",
    username: Annotated[str, Form(max_length=200)] = "",
    role: Annotated[str, Form(max_length=20)] = "apprentice",
    email: Annotated[str, Form(max_length=254)] = "",
    workbooks: Annotated[list[str] | None, Form()] = None,
) -> Response:
    name = name.strip()
    username = username.strip().lower()
    selected = [w for w in (workbooks or []) if _ID_RE.fullmatch(w)]
    email = email.strip()
    form = {"name": name, "username": username, "role": role, "workbooks": selected, "email": email}
    existing = request.app.state.users.all()
    error = None
    if not name:
        error = "admin.users.error_name"
    elif role not in ROLES:
        error = "admin.users.error_role"
    if not error:
        error = _email_problem(request, email)
    if not username and not error:
        username = suggest_username(name, existing)
    if not error and not is_valid_username(username):
        error = "admin.users.error_username"
    elif not error and username in existing:
        error = "admin.users.error_exists"
    if error:
        return page(request, status_code=400, form=form, error=error)
    link = request.app.state.accounts.create_user(
        username, name, role, selected if role == "apprentice" and selected else None
    )
    if email:
        request.app.state.users.set_email(username, email)
    if role != "apprentice" and selected:
        request.app.state.users.set_manages(username, selected)
    return redirect_to_users(request, invite={"username": username, "name": name, "link": link})


def _email_problem(request: Request, email: str, username: str | None = None) -> str | None:
    """Translation key if ``email`` is malformed or belongs to somebody else."""
    if not email:
        return None
    if not re.fullmatch(EMAIL_PATTERN, email):
        return "admin.users.error_email"
    others = request.app.state.users.all().items()
    if any(n != username and u.email and u.email.lower() == email.lower() for n, u in others):
        return "admin.users.error_email_taken"
    return None


@router.post("/users/{username}/email", dependencies=ADMIN_FORM)
def change_email(
    request: Request,
    username: str,
    identity: Admin,
    email: Annotated[str, Form(max_length=254)] = "",
):
    username = _target(request, username, identity)
    email = email.strip()
    if error := _email_problem(request, email, username):
        return page(request, status_code=400, error=error)
    request.app.state.users.set_email(username, email or None)
    return RedirectResponse("/admin/users", status_code=303)


def _target(request: Request, username: str, identity: Identity) -> str:
    if not is_valid_username(username) or request.app.state.users.get(username) is None:
        raise HTTPException(status_code=404)
    return username


@router.post("/users/{username}/reset", dependencies=ADMIN_FORM, response_class=HTMLResponse)
def reset_user(request: Request, username: str, identity: Admin) -> RedirectResponse:
    username = _target(request, username, identity)
    link = request.app.state.accounts.reset_access(username)
    user = request.app.state.users.get(username)
    notice = {"username": username, "name": user.name, "link": link}
    return redirect_to_users(request, invite=notice)


@router.post("/users/{username}/deactivate", dependencies=ADMIN_FORM)
def deactivate_user(request: Request, username: str, identity: Admin):
    username = _target(request, username, identity)
    if username == identity.username:
        return page(request, status_code=400, error="admin.users.error_self")
    request.app.state.accounts.set_active(username, False)
    return RedirectResponse("/admin/users", status_code=303)


@router.post("/users/{username}/activate", dependencies=ADMIN_FORM)
def activate_user(request: Request, username: str, identity: Admin) -> RedirectResponse:
    username = _target(request, username, identity)
    request.app.state.accounts.set_active(username, True)
    return RedirectResponse("/admin/users", status_code=303)


@router.post("/users/{username}/role", dependencies=ADMIN_FORM)
def change_role(
    request: Request,
    username: str,
    identity: Admin,
    role: Annotated[str, Form(max_length=20)] = "",
):
    """Switch a staff account between Fachbetreuer and coordinator."""
    username = _target(request, username, identity)
    if username == identity.username:
        return page(request, status_code=400, error="admin.users.error_self_role")
    user = request.app.state.users.get(username)
    if not user.is_staff or role not in ("coordinator", "trainer"):
        return page(request, status_code=400, error="admin.users.error_role")
    request.app.state.users.set_role(username, role)
    return RedirectResponse("/admin/users", status_code=303)


# --------------------------------------------------------------------------- data export & delete


@router.get("/users/{username}/data")
def user_data(request: Request, username: str, identity: Admin) -> Response:
    username = _target(request, username, identity)
    return data_zip_response(request, username)


@dataclass
class ProgressSummary:
    workbook_id: str
    title: str
    tasks: int | None  # tasks with saved data; None if the file is unreadable
    done: int | None


@dataclass
class DeleteSummary:
    has_credentials: bool
    progress: list[ProgressSummary]
    supervised: int  # tasks with this user as their own Fachbetreuer


def delete_summary(request: Request, username: str) -> DeleteSummary:
    state = request.app.state
    catalogs = state.registry.catalogs()
    progress = []
    for wid, _path in state.progress.files_for(username):
        catalog = catalogs.get(wid)
        title = catalog.workbook.title if catalog else wid
        try:
            data = state.progress.load(wid, username)
        except CorruptProgress:
            progress.append(ProgressSummary(wid, title, None, None))
            continue
        done = sum(1 for tp in data.tasks.values() if tp.done)
        progress.append(ProgressSummary(wid, title, len(data.tasks), done))
    supervised = sum(
        name == username
        for wid in state.registry.catalogs()
        for name in state.users.task_supervisors(wid).values()
    )
    return DeleteSummary(
        has_credentials=state.credentials.get(username) is not None,
        progress=progress,
        supervised=supervised,
    )


def delete_page(
    request: Request, username: str, status_code: int = 200, error: str | None = None
) -> HTMLResponse:
    return render(
        request,
        "admin_user_delete.html",
        status_code=status_code,
        username=username,
        user=request.app.state.users.get(username),
        summary=delete_summary(request, username),
        error=error,
    )


@router.get("/users/{username}/delete", response_class=HTMLResponse)
def confirm_delete(request: Request, username: str, identity: Admin) -> HTMLResponse:
    username = _target(request, username, identity)
    if username == identity.username:
        return page(request, status_code=400, error="user_delete.error_self")
    return delete_page(request, username)


@router.post("/users/{username}/delete", dependencies=ADMIN_FORM, response_class=HTMLResponse)
def delete_user(
    request: Request,
    username: str,
    identity: Admin,
    confirm: Annotated[str, Form(max_length=200)] = "",
) -> Response:
    username = _target(request, username, identity)
    if username == identity.username:
        return page(request, status_code=400, error="user_delete.error_self")
    if confirm.strip() != username:
        return delete_page(request, username, status_code=400, error="user_delete.error_confirm")
    name = request.app.state.users.get(username).name
    request.app.state.accounts.delete_user(
        username, request.app.state.progress, by=identity.username
    )
    return redirect_to_users(request, deleted={"username": username, "name": name})


# --------------------------------------------------------------------------- edit apprentice


def _apprentice(request: Request, username: str) -> User:
    if not is_valid_username(username):
        raise HTTPException(status_code=404)
    user = request.app.state.users.get(username)
    if user is None:
        raise HTTPException(status_code=404)
    return user


def edit_page(
    request: Request, username: str, user: User, status_code: int = 200, **context
) -> HTMLResponse:
    state = request.app.state
    supervisors = {
        wid: ", ".join(state.users.get(n).name for n in state.users.staff_for(wid))
        for wid in state.registry.catalogs()
    }
    return render(
        request,
        "admin_user_edit.html",
        status_code=status_code,
        username=username,
        user=user,
        catalogs=state.registry.catalogs(),
        supervisors=supervisors,
        error=context.get("error"),
        saved=context.get("saved", False),
    )


def _staff(request: Request, username: str) -> User:
    user = _apprentice(request, username)
    if not user.is_staff:
        raise HTTPException(status_code=404)
    return user


@router.get("/users/{username}/workbooks", dependencies=ADMIN, response_class=HTMLResponse)
def trainer_workbooks(request: Request, username: str) -> HTMLResponse:
    """Which workbooks a Fachbetreuer is assigned to, apprentices or not."""
    return render(
        request,
        "admin_trainer_workbooks.html",
        username=username,
        user=_staff(request, username),
        catalogs=request.app.state.registry.catalogs(),
    )


@router.post("/users/{username}/workbooks", dependencies=ADMIN_FORM)
async def save_trainer_workbooks(request: Request, username: str) -> RedirectResponse:
    user = _staff(request, username)
    form = await request.form()
    catalogs = request.app.state.registry.catalogs()
    selected = [w for w in form.getlist("workbooks") if w in catalogs]
    # Keep assignments to workbooks that are currently missing or broken.
    selected += [w for w in user.manages if w not in catalogs]
    request.app.state.users.set_manages(username, selected)
    return RedirectResponse("/admin/users", status_code=303)


@router.get("/users/{username}", dependencies=ADMIN, response_class=HTMLResponse)
def edit_user(request: Request, username: str) -> HTMLResponse:
    user = _apprentice(request, username)
    if user.role != "apprentice":
        raise HTTPException(status_code=404)
    return edit_page(request, username, user)


@router.post("/users/{username}", dependencies=ADMIN_FORM, response_class=HTMLResponse)
async def save_user(request: Request, username: str) -> HTMLResponse:
    user = _apprentice(request, username)
    if user.role != "apprentice":
        raise HTTPException(status_code=404)
    form = await request.form()
    catalogs = request.app.state.registry.catalogs()
    name = str(form.get("name", "")).strip()[:200]
    if not name:
        return edit_page(request, username, user, status_code=400, error="admin.users.error_name")
    selected = [w for w in form.getlist("workbooks") if w in catalogs]
    # Keep assignments to workbooks that are currently missing or broken.
    selected += [w for w in user.workbooks or [] if w not in catalogs]
    request.app.state.users.set_workbooks(username, name, selected)
    return edit_page(request, username, request.app.state.users.get(username), saved=True)


# --------------------------------------------------------------------------- overview


@dataclass
class Cell:
    task_id: str
    number: str
    title: str
    state: str  # open | done | ok | redo
    label: str
    foreign: bool = False  # another Fachbetreuer is in charge of the task


@dataclass
class OverviewRow:
    username: str
    user: User
    modules: list[tuple[str, list[Cell]]]
    done: int
    total: int
    open_checks: int
    supervisor: str


@dataclass
class OverviewSection:
    view: object
    rows: list[OverviewRow]


def _cell_state(tp) -> str:
    if tp is not None and tp.review is not None and tp.review.status == "redo":
        return "redo"
    if tp is not None and tp.done:
        if tp.review is not None and tp.review.status == "ok" and not needs_check(tp):
            return "ok"
        return "done"
    return "open"


def overview_sections(request: Request) -> list[OverviewSection]:
    t = request.app.state.translator
    registry = request.app.state.registry
    store = request.app.state.progress
    users = request.app.state.users.all()
    names = {name: u.name for name, u in users.items()}
    labels = {
        "open": t("overview.state_open"),
        "done": t("overview.state_done"),
        "ok": t("overview.state_ok"),
        "redo": t("overview.state_redo"),
    }
    sections = []
    identity = require_trainer(request)
    directory = request.app.state.users
    for wid in registry.catalogs():
        view = registry.view(wid) if may_view(request, identity, wid) else None
        if view is None:
            continue
        staff_names = directory.staff_for(wid)
        # Tasks that have their own Fachbetreuer, and it is not the viewer.
        foreign = {
            tid: own
            for tid, own in directory.task_supervisors(wid).items()
            if own in staff_names and own != identity.username
        }
        rows = []
        for username, user in sorted(users.items(), key=lambda item: item[1].name.lower()):
            if user.role != "apprentice" or not user.active or not user.may_open(wid):
                continue
            progress = store.load(wid, username)
            modules = []
            for day in view.days:
                for module in day.modules:
                    cells = []
                    for tv in module.tasks:
                        tp = progress.tasks.get(tv.task.id)
                        state = _cell_state(tp)
                        label = f"{tv.number} {tv.task.title} – {labels[state]}"
                        if tp is not None and tp.done_at and state != "open":
                            label += " " + t("overview.done_at", date=german_date(tp.done_at))
                        other = foreign.get(tv.task.id)
                        if other:
                            label += " · " + t("overview.other", name=names.get(other, other))
                        cells.append(
                            Cell(tv.task.id, tv.number, tv.task.title, state, label, bool(other))
                        )
                    modules.append((module.module.code, cells))
            task_ids = list(view.tasks_by_id)
            staff = ", ".join(names.get(n, n) for n in request.app.state.users.staff_for(wid))
            rows.append(
                OverviewRow(
                    username=username,
                    user=user,
                    modules=modules,
                    done=progress.done_count(set(task_ids)),
                    total=len(task_ids),
                    open_checks=sum(
                        needs_check(progress.tasks.get(tid))
                        for tid in task_ids
                        if tid not in foreign
                    ),
                    supervisor=staff,
                )
            )
        sections.append(OverviewSection(view=view, rows=rows))
    return sections


@router.get("/overview", response_class=HTMLResponse)
def overview(request: Request) -> HTMLResponse:
    return render(request, "admin_overview.html", sections=overview_sections(request))


def _active_apprentices(request: Request, workbook_id: str) -> list[tuple[str, User]]:
    """Active apprentices who may open the workbook, sorted by display name."""
    users = request.app.state.users.all()
    return sorted(
        (
            (name, u)
            for name, u in users.items()
            if u.role == "apprentice" and u.active and u.may_open(workbook_id)
        ),
        key=lambda item: (item[1].name.lower(), item[0]),
    )


@router.get("/overview.csv")
def overview_csv(request: Request, workbook: str | None = None) -> Response:
    """All tasks of all active apprentices (optionally of one workbook) as CSV."""
    registry = request.app.state.registry
    identity = require_trainer(request)
    if workbook is not None:
        visible = _ID_RE.fullmatch(workbook) and may_view(request, identity, workbook)
        if not visible or registry.view(workbook) is None:
            raise HTTPException(status_code=404)
        workbook_ids = [workbook]
    else:
        workbook_ids = [w for w in registry.catalogs() if may_view(request, identity, w)]
    store = request.app.state.progress
    rows = []
    for wid in workbook_ids:
        view = registry.view(wid)
        if view is None:
            continue
        for username, user in _active_apprentices(request, wid):
            progress = store.load(wid, username)
            for row in task_rows(request, view, progress, username, user, review_link=True):
                rows.append(row.csv_values())
    content = build_csv(request.app.state.translator, rows)
    filename = f"uebersicht_{workbook or 'alle'}_{local_now():%Y-%m-%d}.csv"
    return csv_response(content, filename)


# --------------------------------------------------------------------------- per task


def assign_page(
    request: Request,
    workbook_id: str | None,
    status_code: int = 200,
    *,
    error: str | None = None,
    saved: bool = False,
) -> HTMLResponse:
    """Optional Fachbetreuer per task, chosen among those of the workbook."""
    state = request.app.state
    registry = state.registry
    views = [v for v in (registry.view(wid) for wid in registry.catalogs()) if v is not None]
    view = registry.view(workbook_id) if workbook_id else None
    staff = [(n, state.users.get(n).name) for n in state.users.staff_for(workbook_id or "")]
    return render(
        request,
        "admin_assign.html",
        status_code=status_code,
        views=views,
        view=view,
        staff=staff,
        current=state.users.task_supervisors(workbook_id or ""),
        error=error,
        saved=saved,
    )


@router.get("/assign", dependencies=ADMIN, response_class=HTMLResponse)
def assign(request: Request, workbook: str | None = None, saved: bool = False) -> HTMLResponse:
    registry = request.app.state.registry
    if workbook is None:
        return assign_page(request, next(iter(registry.catalogs()), None))
    if not _ID_RE.fullmatch(workbook) or registry.view(workbook) is None:
        return assign_page(request, None, status_code=404, error="assign.error_workbook")
    return assign_page(request, workbook, saved=saved)


@router.post("/assign", dependencies=ADMIN_FORM)
async def save_assign(request: Request):
    form = await request.form()
    workbook_id = str(form.get("workbook", ""))
    catalog = request.app.state.registry.get(workbook_id)
    if catalog is None:
        return assign_page(request, None, status_code=400, error="assign.error_workbook")
    staff = request.app.state.users.staff_for(workbook_id)
    tasks: dict[str, str] = {}
    for task in catalog.all_tasks():
        value = str(form.get(f"task:{task.id}", "") or "")
        if value and value not in staff:
            return assign_page(request, workbook_id, 400, error="assign.error_supervisor")
        if value:
            tasks[task.id] = value
    request.app.state.users.set_task_supervisors(workbook_id, tasks)
    return RedirectResponse(f"/admin/assign?workbook={workbook_id}&saved=1", status_code=303)

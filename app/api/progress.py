"""JSON API for progress.

Apprentice endpoints may only touch ``header``, ``answers`` and ``done`` of
their OWN progress (the user comes from the session, never from the URL or
body). Fachbetreuer endpoints may only touch ``review`` and ``signoff``; the
username in their URLs names the apprentice being reviewed, while the acting
Fachbetreuer again comes from the session.

Both roles may append messages to a task's question/answer thread
(``comments``); the author and role are taken from the session as well."""

from __future__ import annotations

import json
from datetime import timedelta
from typing import Annotated, Any, Literal

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, StrictBool, ValidationError

from app.access import may_view
from app.api.common import UploadRejected, single_upload
from app.auth import Identity, get_current_user, is_valid_username, verify_json_api
from app.editor import MAX_ASSET_BYTES
from app.mail import notify
from app.models.catalog import Catalog, HeaderField
from app.models.progress import Comment, Progress, Review, Signoff, TaskProgress
from app.progress import (
    MAX_ANSWER_CHARS,
    MAX_COMMENT_CHARS,
    MAX_IMAGES_PER_ANSWER,
    MAX_REQUEST_BYTES,
    InvalidInput,
    all_task_ids,
    find_task,
    has_content,
    needs_check,
    utcnow,
    validate_answers,
    validate_header,
)
from app.renderer import choice_result, german_datetime, task_hash

router = APIRouter(prefix="/api/progress", dependencies=[Depends(verify_json_api)])

CurrentUser = Annotated[Identity, Depends(get_current_user)]


class TaskPatch(BaseModel):
    model_config = ConfigDict(extra="forbid")

    answers: dict[str, Any] | None = None
    done: StrictBool | None = None


async def read_json(request: Request) -> Any:
    """Request body as JSON, at most ``MAX_REQUEST_BYTES`` (else 413)."""
    length = request.headers.get("content-length")
    if length and (not length.isdigit() or int(length) > MAX_REQUEST_BYTES):
        raise HTTPException(status_code=413)
    body = bytearray()
    async for chunk in request.stream():
        body.extend(chunk)
        if len(body) > MAX_REQUEST_BYTES:
            raise HTTPException(status_code=413)
    try:
        return json.loads(body or b"null")
    except ValueError as exc:
        raise HTTPException(status_code=422) from exc


def apprentice_catalog(request: Request, workbook_id: str, identity: Identity) -> Catalog:
    if identity.user.role != "apprentice":
        raise HTTPException(status_code=403)  # Fachbetreuer only write review/sign-off
    if not identity.user.may_open(workbook_id):
        raise HTTPException(status_code=404)
    catalog = request.app.state.registry.get(workbook_id)
    if catalog is None:
        raise HTTPException(status_code=404)
    return catalog


def summary(catalog: Catalog, progress: Progress) -> dict[str, int]:
    ids = all_task_ids(catalog)
    return {"done": progress.done_count(ids), "total": len(ids)}


def unprocessable(message: str) -> JSONResponse:
    return JSONResponse({"error": message}, status_code=422)


@router.patch("/{workbook_id}/header")
async def patch_header(request: Request, workbook_id: str, identity: CurrentUser):
    catalog = apprentice_catalog(request, workbook_id, identity)
    data = await read_json(request)
    if not isinstance(data, dict):
        return unprocessable("body must be an object of header field values")
    try:
        values = validate_header(catalog.workbook.header_fields, data)
    except InvalidInput as exc:
        return unprocessable(str(exc))

    def change(progress: Progress) -> None:
        progress.header.update(values)

    progress = request.app.state.progress.update(catalog, identity.username, change)
    return {"updated_at": progress.updated_at, "progress": summary(catalog, progress)}


@router.patch("/{workbook_id}/tasks/{task_id}")
async def patch_task(request: Request, workbook_id: str, task_id: str, identity: CurrentUser):
    catalog = apprentice_catalog(request, workbook_id, identity)
    task = find_task(catalog, task_id)
    if task is None:
        return unprocessable(f"unknown task id '{task_id}'")
    try:
        patch = TaskPatch.model_validate(await read_json(request))
    except ValidationError:
        return unprocessable("body must be {answers?: {...}, done?: bool}")
    try:
        answers = validate_answers(task, patch.answers or {})
    except InvalidInput as exc:
        return unprocessable(str(exc))
    current_hash = task_hash(task)

    def change(progress: Progress) -> None:
        tp = progress.tasks.get(task_id) or TaskProgress()
        now = utcnow()
        if answers:
            tp.answers.update(answers)
        done = tp.done if patch.done is None else patch.done
        if (answers or patch.done is not None) and not has_content(task, tp.answers):
            if patch.done:
                raise InvalidInput("an empty task cannot be marked done")
            done = False  # emptied again -> no longer done
        if done != tp.done:
            tp.done = done
            tp.done_at = now if done else None
        if answers or patch.done is not None:
            tp.task_hash = current_hash
            tp.updated_at = now
        progress.tasks[task_id] = tp

    try:
        progress = request.app.state.progress.update(catalog, identity.username, change)
    except InvalidInput as exc:
        return unprocessable(str(exc))
    tp = progress.tasks[task_id]
    checks = {
        a.id: choice_result(a, tp.answers.get(a.id)) if tp.done else None
        for a in task.answers
        if a.correct
    }
    return {
        "updated_at": progress.updated_at,
        "task": {
            "done": tp.done,
            "done_at": tp.done_at,
            "changed": tp.task_hash != current_hash,
            "checks": checks,
        },
        "progress": summary(catalog, progress),
    }


@router.post("/{workbook_id}/submit")
def submit(request: Request, workbook_id: str, identity: CurrentUser, background: BackgroundTasks):
    """Hand in every finished task not handed in since its last change and tell
    the responsible Fachbetreuer."""
    catalog = apprentice_catalog(request, workbook_id, identity)
    ids = [t.id for t in catalog.all_tasks()]
    handed_in: list[str] = []

    def change(progress: Progress) -> None:
        now = utcnow()
        for task_id in ids:
            tp = progress.tasks.get(task_id)
            if not needs_check(tp):
                continue
            if tp.submitted_at and tp.updated_at and tp.submitted_at >= tp.updated_at:
                continue
            tp.submitted_at = now
            handed_in.append(task_id)

    request.app.state.progress.update(catalog, identity.username, change)
    notify(
        request,
        background,
        request.app.state.users.staff_for(workbook_id) if handed_in else [],
        "submitted",
        f"/workbooks/{workbook_id}/users/{identity.username}",
        apprentice=identity.user.name,
        workbook=catalog.workbook.title,
    )
    return {"submitted": len(handed_in)}


# --------------------------------------------------------------------------- image answers


def image_answer(catalog: Catalog, task_id: str, answer_id: str):
    task = find_task(catalog, task_id)
    answer = next((a for a in task.answers if a.id == answer_id), None) if task else None
    if answer is None or answer.type != "image":
        raise HTTPException(status_code=404)
    return task


def change_images(request: Request, catalog, task, username: str, answer_id: str, edit) -> dict:
    """Apply ``edit`` to the file name list of one image answer and save."""
    current_hash = task_hash(task)

    def change(progress: Progress) -> None:
        tp = progress.tasks.get(task.id) or TaskProgress()
        old = tp.answers.get(answer_id)
        names = [n for n in old if isinstance(n, str)] if isinstance(old, list) else []
        tp.answers[answer_id] = edit(names)
        if tp.done and not has_content(task, tp.answers):
            tp.done, tp.done_at = False, None
        tp.task_hash = current_hash
        tp.updated_at = utcnow()
        progress.tasks[task.id] = tp

    progress = request.app.state.progress.update(catalog, username, change)
    tp = progress.tasks[task.id]
    base = f"/workbooks/{progress.workbook}/uploads/{username}"
    return {
        "updated_at": progress.updated_at,
        "images": [{"name": n, "url": f"{base}/{n}"} for n in tp.answers[answer_id]],
        "task": {"done": tp.done, "done_at": tp.done_at, "changed": False},
        "progress": summary(catalog, progress),
    }


@router.post("/{workbook_id}/tasks/{task_id}/answers/{answer_id}/images")
async def upload_image(
    request: Request, workbook_id: str, task_id: str, answer_id: str, identity: CurrentUser
):
    catalog = apprentice_catalog(request, workbook_id, identity)
    task = image_answer(catalog, task_id, answer_id)
    try:
        async with single_upload(request, MAX_ASSET_BYTES) as upload:
            data = upload.file.read(MAX_ASSET_BYTES + 1)
    except UploadRejected as exc:
        return JSONResponse({"error": exc.error}, status_code=exc.status_code)
    if len(data) > MAX_ASSET_BYTES:
        return JSONResponse({"error": "too_large"}, status_code=413)
    store = request.app.state.progress
    try:
        name = store.store_upload(workbook_id, identity.username, data)
    except InvalidInput:
        return JSONResponse({"error": "unsupported_type"}, status_code=415)

    def append(names: list[str]) -> list[str]:
        if len(names) >= MAX_IMAGES_PER_ANSWER:
            raise InvalidInput("too_many")
        return [*names, name]

    try:
        return change_images(request, catalog, task, identity.username, answer_id, append)
    except InvalidInput as exc:
        store.delete_upload(workbook_id, identity.username, name)
        return unprocessable(str(exc))


@router.post("/{workbook_id}/tasks/{task_id}/answers/{answer_id}/images/{name}/delete")
def delete_image(
    request: Request,
    workbook_id: str,
    task_id: str,
    answer_id: str,
    name: str,
    identity: CurrentUser,
):
    catalog = apprentice_catalog(request, workbook_id, identity)
    task = image_answer(catalog, task_id, answer_id)

    def drop(names: list[str]) -> list[str]:
        if name not in names:
            raise HTTPException(status_code=404)
        return [n for n in names if n != name]

    result = change_images(request, catalog, task, identity.username, answer_id, drop)
    request.app.state.progress.delete_upload(workbook_id, identity.username, name)
    return result


# --------------------------------------------------------------------------- Fachbetreuer


class ReviewPatch(BaseModel):
    model_config = ConfigDict(extra="forbid")

    status: Literal["ok", "redo"] | None = None
    comment: Annotated[str, Field(max_length=MAX_ANSWER_CHARS)] = ""


class SignoffPatch(BaseModel):
    model_config = ConfigDict(extra="forbid")

    comment: Annotated[str, Field(max_length=MAX_ANSWER_CHARS)] = ""
    date: str = ""


def reviewed_catalog(
    request: Request, workbook_id: str, username: str, identity: Identity
) -> Catalog:
    """Catalog for reviewing ``username``'s workbook; only Fachbetreuer (403 otherwise)."""
    if not identity.is_trainer:
        raise HTTPException(status_code=403)
    user = request.app.state.users.get(username) if is_valid_username(username) else None
    if user is None or user.role != "apprentice" or not user.may_open(workbook_id):
        raise HTTPException(status_code=404)
    catalog = request.app.state.registry.get(workbook_id)
    if catalog is None or not may_view(request, identity, workbook_id):
        raise HTTPException(status_code=404)
    return catalog


# The review comment is autosaved while the Fachbetreuer types. Saves by the same
# Fachbetreuer within this window that keep the status and only change the comment
# continue the same review instead of filling the history with half-typed text.
# A changed status, another Fachbetreuer, an older review or clearing the review
# always moves the previous review into the history.
REVIEW_EDIT_WINDOW = timedelta(minutes=10)


def is_ongoing_edit(old: Review, status: str | None, username: str, now) -> bool:
    return (
        old.status == status
        and old.reviewed_by == username
        and old.reviewed_at is not None
        and now - old.reviewed_at < REVIEW_EDIT_WINDOW
    )


@router.patch("/{workbook_id}/users/{username}/tasks/{task_id}/review")
async def patch_review(
    request: Request, workbook_id: str, username: str, task_id: str, identity: CurrentUser
):
    catalog = reviewed_catalog(request, workbook_id, username, identity)
    if find_task(catalog, task_id) is None:
        return unprocessable(f"unknown task id '{task_id}'")
    try:
        data = ReviewPatch.model_validate(await read_json(request))
    except ValidationError:
        return unprocessable("body must be {status: 'ok'|'redo'|null, comment: str}")

    def change(progress: Progress) -> None:
        tp = progress.tasks.get(task_id) or TaskProgress()
        now = utcnow()
        old = tp.review
        clearing = data.status is None and not data.comment
        changed = old is not None and (old.status, old.comment) != (data.status, data.comment)
        if changed and (clearing or not is_ongoing_edit(old, data.status, identity.username, now)):
            tp.review_history.append(old)
        # "Nacharbeiten" hands the task back: the tick goes, and ticking it again
        # puts it on the Fachbetreuer's list. Saving "redo" again after a rework
        # hands it back once more.
        if data.status == "redo" and (old is None or old.status != "redo" or needs_check(tp)):
            tp.done, tp.done_at = False, None
        if clearing:
            tp.review = None
        else:
            tp.review = Review(
                status=data.status,
                comment=data.comment,
                reviewed_by=identity.username,
                reviewed_at=now,
            )
        progress.tasks[task_id] = tp

    progress = request.app.state.progress.update(catalog, username, change)
    review = progress.tasks[task_id].review
    return {"updated_at": progress.updated_at, "review": review}


@router.patch("/{workbook_id}/users/{username}/signoff")
async def patch_signoff(request: Request, workbook_id: str, username: str, identity: CurrentUser):
    catalog = reviewed_catalog(request, workbook_id, username, identity)
    if not catalog.workbook.signoff.enabled:
        return unprocessable("sign-off is disabled for this workbook")
    try:
        data = SignoffPatch.model_validate(await read_json(request))
        signed_on = validate_header(
            [HeaderField(id="date", label="date", type="date")], {"date": data.date}
        )["date"]
    except (ValidationError, InvalidInput):
        return unprocessable("body must be {comment: str, date: 'YYYY-MM-DD' or ''}")

    def change(progress: Progress) -> None:
        progress.signoff = Signoff(
            comment=data.comment,
            date=signed_on or None,
            by=identity.username if (signed_on or data.comment) else None,
        )

    progress = request.app.state.progress.update(catalog, username, change)
    return {"updated_at": progress.updated_at, "signoff": progress.signoff}


# --------------------------------------------------------------------------- comments


class CommentPost(BaseModel):
    model_config = ConfigDict(extra="forbid")

    text: Annotated[str, Field(max_length=MAX_COMMENT_CHARS)]


async def add_comment(
    request: Request,
    catalog: Catalog,
    owner: str,
    task_id: str,
    identity: Identity,
    background: BackgroundTasks,
):
    """Append a message by the session user to ``owner``'s thread of ``task_id``."""
    if find_task(catalog, task_id) is None:
        return unprocessable(f"unknown task id '{task_id}'")
    try:
        data = CommentPost.model_validate(await read_json(request))
    except ValidationError:
        return unprocessable(f"body must be {{text: str}} with 1-{MAX_COMMENT_CHARS} characters")
    text = data.text.strip()
    if not text:
        return unprocessable("text must not be empty")
    comment = Comment(
        author=identity.username,
        role="trainer" if identity.is_trainer else "apprentice",
        text=text,
        at=utcnow(),
    )

    def change(progress: Progress) -> None:
        tp = progress.tasks.get(task_id) or TaskProgress()
        tp.comments.append(comment)
        progress.tasks[task_id] = tp

    progress = request.app.state.progress.update(catalog, owner, change)
    wid = catalog.workbook.id
    if identity.is_trainer:
        to, kind, path = [owner], "answered", f"/workbooks/{wid}#task-{task_id}"
    else:
        to = request.app.state.users.staff_for(wid)
        kind, path = "question", f"/workbooks/{wid}/users/{owner}#task-{task_id}"
    if to:
        notify(
            request,
            background,
            to,
            kind,
            path,
            sender=identity.user.name,
            workbook=catalog.workbook.title,
        )
    return {
        "updated_at": progress.updated_at,
        "comment": comment,
        "author_name": identity.user.name,
        "at_text": german_datetime(comment.at),
    }


@router.post("/{workbook_id}/tasks/{task_id}/comments")
async def post_own_comment(
    request: Request,
    workbook_id: str,
    task_id: str,
    identity: CurrentUser,
    background: BackgroundTasks,
):
    catalog = apprentice_catalog(request, workbook_id, identity)
    return await add_comment(request, catalog, identity.username, task_id, identity, background)


@router.post("/{workbook_id}/users/{username}/tasks/{task_id}/comments")
async def post_review_comment(
    request: Request,
    workbook_id: str,
    username: str,
    task_id: str,
    identity: CurrentUser,
    background: BackgroundTasks,
):
    catalog = reviewed_catalog(request, workbook_id, username, identity)
    return await add_comment(request, catalog, username, task_id, identity, background)

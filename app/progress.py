"""Per-user progress files: ``progress/<workbook-id>/<username>.json``.

Writes are atomic (temp file + ``os.replace``) under a per-file lock; files are
created with mode 0600 and directories with 0700. Ids are validated before they
are used in a path.
"""

from __future__ import annotations

import contextlib
import json
import logging
import re
import secrets
import shutil
from collections.abc import Callable
from datetime import UTC, date, datetime
from pathlib import Path

from pydantic import ValidationError

from app.files import atomic_write, ensure_private_dir, locked
from app.images import detect_image_type
from app.models.catalog import ID_PATTERN, Answer, Catalog, HeaderField, Task
from app.models.progress import AnswerValue, Progress
from app.renderer import UPLOAD_NAME_RE

log = logging.getLogger(__name__)

_ID_RE = re.compile(ID_PATTERN)
UPLOADS = "uploads"  # progress/<workbook>/uploads/<username>/
MAX_ANSWER_CHARS = 20_000
MAX_REQUEST_BYTES = 1_000_000
MAX_COMMENT_CHARS = 5_000
MAX_TABLE_ROWS = 50
MAX_CELL_CHARS = 2_000
MAX_IMAGES_PER_ANSWER = 5


class InvalidInput(ValueError):
    """Client data that does not fit the catalog (-> HTTP 422)."""


class CorruptProgress(RuntimeError):
    """A progress file exists but cannot be read; it is never overwritten."""


def utcnow() -> datetime:
    return datetime.now(UTC)


class ProgressStore:
    def __init__(self, root: Path) -> None:
        self.root = root

    def path(self, workbook_id: str, username: str) -> Path:
        if not _ID_RE.fullmatch(workbook_id) or not _ID_RE.fullmatch(username):
            raise ValueError("invalid id in progress path")
        return self.root / workbook_id / f"{username}.json"

    def load(self, workbook_id: str, username: str) -> Progress:
        path = self.path(workbook_id, username)
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            return Progress.model_validate(data)
        except FileNotFoundError:
            return Progress(workbook=workbook_id, user=username)
        except (ValueError, ValidationError) as exc:
            log.error("progress.invalid workbook=%s user=%s", workbook_id, username)
            raise CorruptProgress(str(path)) from exc

    def exists(self, workbook_id: str, username: str) -> bool:
        return self.path(workbook_id, username).is_file()

    def files_for(self, username: str) -> list[tuple[str, Path]]:
        """``(workbook id, path)`` of every progress file of ``username``."""
        if not _ID_RE.fullmatch(username):
            raise ValueError("invalid id in progress path")
        if not self.root.is_dir():
            return []
        found = []
        for directory in sorted(self.root.iterdir()):
            if not directory.is_dir() or not _ID_RE.fullmatch(directory.name):
                continue
            path = directory / f"{username}.json"
            if path.is_file():
                found.append((directory.name, path))
        return found

    def delete_user(self, username: str) -> int:
        """Delete every progress file (and its lock file) of ``username``."""
        files = self.files_for(username)
        if self.root.is_dir():
            for directory in self.root.iterdir():
                if directory.is_dir() and _ID_RE.fullmatch(directory.name):
                    shutil.rmtree(directory / UPLOADS / username, ignore_errors=True)
        for _, path in files:
            with locked(path):
                path.unlink(missing_ok=True)
        if self.root.is_dir():
            for directory in self.root.iterdir():
                if directory.is_dir() and _ID_RE.fullmatch(directory.name):
                    (directory / f"{username}.json.lock").unlink(missing_ok=True)
        if files:
            log.info("progress.deleted user=%s files=%d", username, len(files))
        return len(files)

    def count_for_workbook(self, workbook_id: str) -> int:
        """Number of users with a progress file for ``workbook_id``."""
        if not _ID_RE.fullmatch(workbook_id):
            raise ValueError("invalid id in progress path")
        directory = self.root / workbook_id
        return len(list(directory.glob("*.json"))) if directory.is_dir() else 0

    def delete_workbook(self, workbook_id: str) -> int:
        """Delete every progress file of ``workbook_id`` (all users)."""
        if not _ID_RE.fullmatch(workbook_id):
            raise ValueError("invalid id in progress path")
        directory = self.root / workbook_id
        if not directory.is_dir():
            return 0
        count = 0
        for path in directory.glob("*.json"):
            with locked(path):
                path.unlink(missing_ok=True)
            count += 1
        shutil.rmtree(directory / UPLOADS, ignore_errors=True)
        for lock in directory.glob("*.lock"):
            lock.unlink(missing_ok=True)
        with contextlib.suppress(OSError):
            directory.rmdir()
        log.info("progress.workbook_deleted workbook=%s files=%d", workbook_id, count)
        return count

    def upload_dir(self, workbook_id: str, username: str) -> Path:
        self.path(workbook_id, username)  # validates both ids
        return self.root / workbook_id / UPLOADS / username

    def store_upload(self, workbook_id: str, username: str, data: bytes) -> str:
        """Save one uploaded image under a random name; only image data is accepted."""
        ext = detect_image_type(data[:16])
        if ext is None:
            raise InvalidInput("unsupported image type")
        directory = self.upload_dir(workbook_id, username)
        for folder in (self.root, self.root / workbook_id, directory.parent, directory):
            ensure_private_dir(folder)
        name = f"{secrets.token_hex(8)}.{ext}"
        atomic_write(directory / name, data)
        return name

    def delete_upload(self, workbook_id: str, username: str, name: str) -> None:
        if UPLOAD_NAME_RE.fullmatch(name):
            (self.upload_dir(workbook_id, username) / name).unlink(missing_ok=True)

    def update(
        self, catalog: Catalog, username: str, change: Callable[[Progress], None]
    ) -> Progress:
        workbook_id = catalog.workbook.id
        path = self.path(workbook_id, username)
        ensure_private_dir(self.root)
        ensure_private_dir(path.parent)
        with locked(path):
            progress = self.load(workbook_id, username)
            change(progress)
            progress.workbook_version = catalog.workbook.version
            progress.updated_at = utcnow()
            atomic_write(path, progress.model_dump_json(indent=2) + "\n")
            return progress


# --------------------------------------------------------------------------- validation


def find_task(catalog: Catalog, task_id: str) -> Task | None:
    return next((t for t in catalog.all_tasks() if t.id == task_id), None)


def all_task_ids(catalog: Catalog) -> set[str]:
    return {t.id for t in catalog.all_tasks()}


def _check_text(value: object, answer_id: str) -> str:
    if not isinstance(value, str):
        raise InvalidInput(f"answer '{answer_id}' must be a string")
    if len(value) > MAX_ANSWER_CHARS:
        raise InvalidInput(f"answer '{answer_id}' is longer than {MAX_ANSWER_CHARS} characters")
    return value


def _check_date(value: object, field: str) -> str:
    text = _check_text(value, field)
    if text:
        try:
            date.fromisoformat(text)
        except ValueError as exc:
            raise InvalidInput(f"'{field}' must be a date (YYYY-MM-DD)") from exc
    return text


def _check_table(value: object, answer: Answer) -> list[list[str]]:
    width = len(answer.columns or [])
    if not isinstance(value, list) or len(value) > MAX_TABLE_ROWS:
        raise InvalidInput(f"answer '{answer.id}' must be a list of at most {MAX_TABLE_ROWS} rows")
    for row in value:
        if not isinstance(row, list) or len(row) != width:
            raise InvalidInput(f"answer '{answer.id}' needs {width} cells per row")
        if not all(isinstance(c, str) and len(c) <= MAX_CELL_CHARS for c in row):
            raise InvalidInput(f"answer '{answer.id}' has an invalid cell")
    return value


def validate_answer(answer: Answer, value: object) -> AnswerValue:
    if answer.type in ("text", "short"):
        return _check_text(value, answer.id)
    if answer.type == "date":
        return _check_date(value, answer.id)
    if answer.type == "table":
        return _check_table(value, answer)
    if answer.type == "image":
        raise InvalidInput(f"answer '{answer.id}' is changed by uploading images")
    choices = (answer.items if answer.type == "checklist" else answer.options) or []
    multi = answer.type == "checklist" or answer.multiple
    if multi:
        if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
            raise InvalidInput(f"answer '{answer.id}' must be a list of strings")
        unknown = [v for v in value if v not in choices]
        if unknown:
            raise InvalidInput(f"answer '{answer.id}' has unknown options")
        return [c for c in choices if c in value]  # catalog order, no duplicates
    if not isinstance(value, str) or (value and value not in choices):
        raise InvalidInput(f"answer '{answer.id}' must be one of the options")
    return value


def is_filled(value: object) -> bool:
    if isinstance(value, str):
        return bool(value.strip())
    if isinstance(value, list):
        return any(is_filled(v) for v in value)
    return False


def has_content(task: Task, answers: dict[str, AnswerValue]) -> bool:
    """A task with answer fields needs at least one filled field to be done."""
    return not task.answers or any(is_filled(answers.get(a.id)) for a in task.answers)


def validate_answers(task: Task, answers: dict[str, object]) -> dict[str, AnswerValue]:
    by_id = {a.id: a for a in task.all_answers}
    clean: dict[str, AnswerValue] = {}
    for answer_id, value in answers.items():
        answer = by_id.get(answer_id)
        if answer is None:
            raise InvalidInput(f"unknown answer id '{answer_id}'")
        clean[answer_id] = validate_answer(answer, value)
    return clean


def validate_header(fields: list[HeaderField], values: dict[str, object]) -> dict[str, str]:
    by_id = {f.id: f for f in fields}
    clean: dict[str, str] = {}
    for field_id, value in values.items():
        field = by_id.get(field_id)
        if field is None:
            raise InvalidInput(f"unknown header field '{field_id}'")
        clean[field_id] = (
            _check_date(value, field_id) if field.type == "date" else _check_text(value, field_id)
        )
    return clean


# --------------------------------------------------------------------------- review helpers


def responsible_tasks(users, workbook_id: str, trainer: str, task_ids: list[str]) -> list[str]:
    """Task ids of the workbook ``trainer`` is in charge of (``UserDirectory.responsible``)."""
    return [tid for tid in task_ids if trainer in users.responsible(workbook_id, tid)]


def needs_check(tp) -> bool:
    """Done, and not reviewed since the apprentice last changed it."""
    if tp is None or not tp.done:
        return False
    review = tp.review
    if review is None or review.status is None or review.reviewed_at is None:
        return True
    return bool(tp.updated_at and tp.updated_at > review.reviewed_at)


def last_comment_role(tp) -> str | None:
    """Role of whoever wrote the last message in the task's thread (None if empty)."""
    if tp is None or not tp.comments:
        return None
    return tp.comments[-1].role


def open_question(tp) -> bool:
    """Open question ("Rückfrage offen"): the last message is from the apprentice."""
    return last_comment_role(tp) == "apprentice"


def needs_attention(tp) -> bool:
    """Something for the Fachbetreuer to do: a check or an open question."""
    return needs_check(tp) or open_question(tp)


def orphaned_answers(catalog: Catalog, progress: Progress) -> list[tuple[str, str, AnswerValue]]:
    """Saved answers whose task or answer field no longer exists in the catalog."""
    tasks = {t.id: t for t in catalog.all_tasks()}
    orphans = []
    for task_id, tp in sorted(progress.tasks.items()):
        task = tasks.get(task_id)
        known = {a.id for a in task.all_answers} if task else set()
        for answer_id, value in tp.answers.items():
            if answer_id not in known:
                orphans.append((task_id, answer_id, value))
    return orphans


TASK_STATES = ("open", "waiting", "recheck", "ok", "redo")


def task_state(tp) -> str:
    """open | waiting (done, not reviewed) | recheck (changed after review) | ok | redo."""
    if tp is None:
        return "open"
    review = tp.review
    if review is not None and review.status == "redo":
        return "recheck" if needs_check(tp) else "redo"
    if not tp.done:
        return "open"
    if review is None or review.status is None:
        return "waiting"
    if needs_check(tp):
        return "recheck"
    return "ok"

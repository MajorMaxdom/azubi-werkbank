"""Models for ``users.yaml`` (human-editable) and ``data/credentials.json`` (app-managed)."""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.models.catalog import Id

# coordinator ("Ausbildungskoordinator") administers users and assignments and
# stands above the Fachbetreuer (trainer); both supervise apprentices.
Role = Literal["coordinator", "trainer", "apprentice"]
STAFF_ROLES: tuple[str, ...] = ("coordinator", "trainer")


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


EMAIL_PATTERN = r"^[^@\s,;<>]+@[^@\s,;<>]+\.[^@\s,;<>]+$"


class Supervision(Strict):
    """Fachbetreuer for one workbook of an apprentice."""

    default: Id | None = None
    tasks: dict[Id, Id] = {}


class User(Strict):
    name: str = Field(min_length=1)
    role: Role
    email: str | None = Field(None, pattern=EMAIL_PATTERN, max_length=254)
    workbooks: list[Id] | None = None  # None = all workbooks
    active: bool = True
    supervisors: dict[Id, Supervision] = {}  # old format, only read by app.migrate
    manages: list[Id] = []  # staff: workbooks they look after

    @property
    def is_staff(self) -> bool:
        return self.role in STAFF_ROLES

    def may_open(self, workbook_id: str) -> bool:
        """Apprentices work on their listed workbooks; staff access is ``app.access``."""
        return self.is_staff or workbook_id in (self.workbooks or [])


class UsersFile(Strict):
    version: int = 1
    # workbook id -> task id -> the Fachbetreuer in charge of this task
    task_supervisors: dict[Id, dict[Id, Id]] = {}
    users: dict[Id, User] = {}

    @field_validator("users", mode="before")
    @classmethod
    def _none_is_empty(cls, value):
        return {} if value is None else value


class Invite(Strict):
    token_hash: str
    expires_at: datetime


class Credential(Strict):
    password_hash: str | None = None
    session_version: int = 1
    invite: Invite | None = None
    failed_attempts: int = 0
    locked_until: datetime | None = None


class CredentialsFile(Strict):
    users: dict[Id, Credential] = {}

"""Which workbooks and apprentices a user may see, decided in one place.

Apprentices see the workbooks assigned to them. Coordinators see everything (as do
Fachbetreuer while no coordinator exists, see ``app.auth.may_admin``).

A Fachbetreuer who is assigned to a workbook (``manages``) or is its ``owner``
sees every apprentice who has it. A Fachbetreuer who only supervises apprentices
in it sees the workbook and just those apprentices.
"""

from __future__ import annotations

from fastapi import Request

from app.auth import Identity
from app.models.users import User


def may_view(request: Request, identity: Identity, workbook_id: str) -> bool:
    if not identity.is_trainer:
        return identity.user.may_open(workbook_id)
    if identity.can_admin or _responsible(request, identity, workbook_id):
        return True
    return any(
        user.active and _supervises(identity, user, workbook_id)
        for user in request.app.state.users.all().values()
    )


def may_view_apprentice(
    request: Request, identity: Identity, workbook_id: str, username: str
) -> bool:
    """May this Fachbetreuer or coordinator see ``username``'s answers in the workbook?"""
    if not identity.is_trainer:
        return False
    if identity.can_admin or _responsible(request, identity, workbook_id):
        return True
    user = request.app.state.users.get(username)
    return user is not None and _supervises(identity, user, workbook_id)


def _responsible(request: Request, identity: Identity, workbook_id: str) -> bool:
    """Assigned to the whole workbook: by a coordinator or as its owner."""
    catalog = request.app.state.registry.get(workbook_id)
    if catalog is None:
        return False
    return workbook_id in identity.user.manages or catalog.workbook.owner == identity.username


def _supervises(identity: Identity, user: User, workbook_id: str) -> bool:
    if user.role != "apprentice" or not user.may_open(workbook_id):
        return False
    supervision = user.supervisors.get(workbook_id)
    if supervision is None:
        return False
    return identity.username in (supervision.default, *supervision.tasks.values())


def may_view_entry(request: Request, identity: Identity, entry) -> bool:
    """For catalog files: one that never loaded has no id, only coordinators see it."""
    if identity.can_admin:
        return True
    return entry.catalog is not None and may_view(request, identity, entry.catalog.workbook.id)

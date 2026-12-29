"""Which workbooks a user may see, decided in one place.

Apprentices see the workbooks assigned to them. Coordinators see everything (as do
Fachbetreuer while no coordinator exists, see ``app.auth.may_admin``). A
Fachbetreuer sees a workbook they are responsible for: assigned to it by a
coordinator (``manages``), as its ``owner``, or as Fachbetreuer of at least one
apprentice who currently has it. In such a workbook
they see every apprentice who has it, so they can stand in for each other.
"""

from __future__ import annotations

from fastapi import Request

from app.auth import Identity


def may_view(request: Request, identity: Identity, workbook_id: str) -> bool:
    if not identity.is_trainer:
        return identity.user.may_open(workbook_id)
    if identity.can_admin:
        return True
    catalog = request.app.state.registry.get(workbook_id)
    if catalog is None:
        return False
    me = identity.username
    if catalog.workbook.owner == me or workbook_id in identity.user.manages:
        return True
    for user in request.app.state.users.all().values():
        if user.role != "apprentice" or not user.active or not user.may_open(workbook_id):
            continue
        supervision = user.supervisors.get(workbook_id)
        if supervision and me in (supervision.default, *supervision.tasks.values()):
            return True
    return False


def may_view_entry(request: Request, identity: Identity, entry) -> bool:
    """For catalog files: one that never loaded has no id, only coordinators see it."""
    if identity.can_admin:
        return True
    return entry.catalog is not None and may_view(request, identity, entry.catalog.workbook.id)

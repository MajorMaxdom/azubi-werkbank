"""Which workbooks a user may see, decided in one place.

Coordinators see everything (as do Fachbetreuer while no coordinator exists, see
``app.auth.may_admin``). Everyone else sees the workbooks entered for them:
apprentices in ``workbooks``, Fachbetreuer in ``manages``. A Fachbetreuer sees
every apprentice of their workbooks.
"""

from __future__ import annotations

from fastapi import Request

from app.auth import Identity


def may_view(request: Request, identity: Identity, workbook_id: str) -> bool:
    if not identity.is_trainer:
        return identity.user.may_open(workbook_id)
    return identity.can_admin or workbook_id in identity.user.manages


def may_view_entry(request: Request, identity: Identity, entry) -> bool:
    """For catalog files: one that never loaded has no id, only coordinators see it."""
    if identity.can_admin:
        return True
    return entry.catalog is not None and may_view(request, identity, entry.catalog.workbook.id)

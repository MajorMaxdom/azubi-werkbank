"""One-time conversion of ``users.yaml`` to version 2 (2.0.0).

Version 1 assigned Fachbetreuer per apprentice and workbook. Version 2 assigns
both to the workbook: staff list it in ``manages``, apprentices in ``workbooks``.
The old file is kept as ``users.yaml.v1.bak``.
"""

from __future__ import annotations

import logging

from ruamel.yaml.comments import CommentedMap, CommentedSeq

from app.auth import UserDirectory
from app.files import PRIVATE_FILE_MODE, atomic_write
from app.loader import Registry

log = logging.getLogger(__name__)


def migrate_users(users: UserDirectory, registry: Registry) -> None:
    if not users.path.exists() or users.error or users.version() >= 2:
        return
    backup = users.path.with_name(users.path.name + ".v1.bak")
    atomic_write(backup, users.path.read_text(encoding="utf-8"), mode=PRIVATE_FILE_MODE)
    catalogs = registry.catalogs()
    accounts = users.all()

    manages: dict[str, set[str]] = {n: set(u.manages) for n, u in accounts.items() if u.is_staff}
    # workbook -> task -> names found (None: an apprentice without an own entry)
    per_task: dict[str, dict[str, set[str]]] = {}
    for wid, catalog in catalogs.items():
        if catalog.workbook.owner in manages:
            manages[catalog.workbook.owner].add(wid)
    for user in accounts.values():
        if user.role != "apprentice":
            continue
        for wid, supervision in user.supervisors.items():
            for name in (supervision.default, *supervision.tasks.values()):
                if name in manages:
                    manages[name].add(wid)
            for task_id, name in supervision.tasks.items():
                per_task.setdefault(wid, {}).setdefault(task_id, set()).add(name)

    tasks: dict[str, dict[str, str]] = {}
    for wid, entries in per_task.items():
        for task_id, names in entries.items():
            if len(names) == 1 and next(iter(names)) in manages:
                tasks.setdefault(wid, {})[task_id] = next(iter(names))
            else:
                log.warning("migrate.task_supervisor_dropped workbook=%s task=%s", wid, task_id)

    def flow(values: list[str]) -> CommentedSeq:
        seq = CommentedSeq(values)
        seq.fa.set_flow_style()
        return seq

    def change(doc: CommentedMap) -> None:
        for username, entry in doc["users"].items():
            user = accounts.get(username)
            if user is None:
                continue
            entry.pop("supervisors", None)
            if user.role == "apprentice" and user.workbooks is None and catalogs:
                entry["workbooks"] = flow(list(catalogs))
            if user.is_staff and manages[username]:
                entry["manages"] = flow(sorted(manages[username]))
        doc.pop("version", None)
        doc.insert(0, "version", 2)
        if tasks:
            doc.insert(1, "task_supervisors", CommentedMap(tasks))

    users._modify_document(change)
    log.info("migrate.users_done users=%d backup=%s", len(accounts), backup.name)

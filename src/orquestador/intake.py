"""Entrada de trabajo desde Jira: tomar un ticket como tarea y, en full, recoger solos los tickets etiquetados."""
from __future__ import annotations

from .db import TERMINAL, Db
from .errors import OrqError
from .profile import ProjectProfile


def take(db: Db, profile: ProjectProfile, client, key: str, mode: str) -> str:
    if mode not in profile.permissions.modes:
        raise OrqError(f"el proyecto {profile.slug} no permite el modo {mode}")
    prev = db.task_for_jira(profile.slug, key)
    if prev and prev["status"] not in TERMINAL:
        raise OrqError(f"{key} ya está en curso como {prev['id']} ({prev['status']})")
    issue = client.issue(key)
    task_id = key if not db.task(key, required=False) else f"{key}-{len(db.tasks(profile.slug)) + 1}"
    db.create_task(task_id, profile.slug, issue.summary or key, issue.requirement(), mode, jira_key=key)
    return task_id


def pull_auto(db: Db, profile: ProjectProfile, client) -> list[str]:
    """Tickets del JQL con la etiqueta de auto que aún no se han tomado → tareas en `jira.auto_mode`."""
    label = profile.jira.auto_label
    taken = []
    for issue in client.search():
        if label not in issue.labels or db.task_for_jira(profile.slug, issue.key):
            continue
        taken.append(take(db, profile, client, issue.key, profile.jira.auto_mode))
    return taken

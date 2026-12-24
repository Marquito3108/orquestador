"""SQLite de dominio (proyectos, tareas, eventos). El estado del grafo vive aparte, en el checkpointer de LangGraph."""
from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

from . import paths
from .errors import OrqError

SCHEMA = """
CREATE TABLE IF NOT EXISTS projects (
    slug TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    root TEXT NOT NULL,
    profile_path TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS tasks (
    id TEXT PRIMARY KEY,
    project TEXT NOT NULL REFERENCES projects(slug),
    title TEXT NOT NULL,
    requirement TEXT NOT NULL,
    mode TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending',
    detail TEXT NOT NULL DEFAULT '',
    pending_gate TEXT,
    parent TEXT,
    jira_key TEXT,
    plan TEXT,
    cost_usd REAL NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS backlog (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    project TEXT NOT NULL,
    task_id TEXT,
    kind TEXT NOT NULL,
    title TEXT NOT NULL,
    detail TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'open',
    created_at TEXT NOT NULL,
    resolved_at TEXT,
    resolution TEXT
);
CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    task_id TEXT NOT NULL,
    ts TEXT NOT NULL,
    kind TEXT NOT NULL,
    detail TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS events_task ON events(task_id);
CREATE TABLE IF NOT EXISTS counters (
    name TEXT PRIMARY KEY,
    value INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS adr_numbers (
    project TEXT NOT NULL,
    number INTEGER NOT NULL,
    task_id TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    PRIMARY KEY (project, number)
);
"""
TASK_ID_SLUG = 28
# plan del chat; gasto acumulado en USD; segundos activos (agentes y comandos), para el tope por tarea
ADDED_TASK_COLUMNS = {"plan": "TEXT", "cost_usd": "REAL NOT NULL DEFAULT 0", "active_s": "REAL NOT NULL DEFAULT 0"}
TERMINAL = ("done", "deferred", "rejected", "aborted", "failed")
# question = pregunta abierta del plan · decision = requiere decidir (ADR, alcance) · deferred = tarea que full no pudo cerrar
# followup = trabajo detectado fuera del alcance que requiere decisión · critical = motivo por el que full se detuvo
BACKLOG_KINDS = ("question", "decision", "deferred", "followup", "critical")


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class Db:
    def __init__(self, path: Path | None = None):
        self.path = path or paths.domain_db()
        self.conn = sqlite3.connect(self.path)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA foreign_keys = ON")
        self.conn.executescript(SCHEMA)
        self._migrate()

    def _migrate(self) -> None:
        """Columnas agregadas después de la primera versión: las bases existentes se actualizan al abrirlas."""
        have = {r["name"] for r in self.conn.execute("PRAGMA table_info(tasks)")}
        with self.conn:
            for col, ddl in ADDED_TASK_COLUMNS.items():
                if col not in have:
                    self.conn.execute(f"ALTER TABLE tasks ADD COLUMN {col} {ddl}")

    def close(self) -> None:
        self.conn.close()

    # proyectos
    def upsert_project(self, slug: str, name: str, root: str, profile_path: str) -> None:
        t = now()
        with self.conn:
            self.conn.execute(
                "INSERT INTO projects(slug, name, root, profile_path, created_at, updated_at) VALUES (?,?,?,?,?,?) "
                "ON CONFLICT(slug) DO UPDATE SET name=excluded.name, root=excluded.root, "
                "profile_path=excluded.profile_path, updated_at=excluded.updated_at",
                (slug, name, root, profile_path, t, t))

    def projects(self) -> list[sqlite3.Row]:
        return self.conn.execute("SELECT * FROM projects ORDER BY slug").fetchall()

    # tareas
    def create_task(self, task_id: str, project: str, title: str, requirement: str, mode: str,
                    parent: str | None = None, jira_key: str | None = None, plan: dict | None = None) -> None:
        if self.task(task_id, required=False):
            raise OrqError(f"ya existe la tarea {task_id}")
        t = now()
        with self.conn:
            self.conn.execute("INSERT INTO tasks(id, project, title, requirement, mode, parent, jira_key, plan, "
                              "created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?,?)",
                              (task_id, project, title, requirement, mode, parent, jira_key,
                               json.dumps(plan, ensure_ascii=False) if plan else None, t, t))
        self.event(task_id, "created", f"modo {mode}" + (f", lanzada por {parent}" if parent else "")
                   + (", con plan del chat" if plan else ""))

    def task_for_jira(self, project: str, key: str) -> sqlite3.Row | None:
        return self.conn.execute("SELECT * FROM tasks WHERE project = ? AND jira_key = ? ORDER BY created_at DESC",
                                 (project, key)).fetchone()

    def pending(self, project: str | None = None, mode: str | None = None) -> list[sqlite3.Row]:
        q, args = "SELECT * FROM tasks WHERE status = 'pending'", []
        if project:
            q += " AND project = ?"; args.append(project)
        if mode:
            q += " AND mode = ?"; args.append(mode)
        return self.conn.execute(q + " ORDER BY created_at, rowid", args).fetchall()

    # ADR (ADR 0036): la serie de un proyecto se reserva aquí para que dos tareas concurrentes no repitan número
    def reserve_adr_number(self, project: str, task_id: str, floor: int) -> int:
        """Primer número libre por encima de `floor` (el máximo que ya existe en los repos) y de lo ya reservado."""
        with self.conn:
            row = self.conn.execute("SELECT MAX(number) FROM adr_numbers WHERE project = ?", (project,)).fetchone()
            n = max(int(row[0] or 0), floor) + 1
            self.conn.execute("INSERT INTO adr_numbers(project, number, task_id, created_at) VALUES (?,?,?,?)",
                              (project, n, task_id, now()))
        return n

    # backlog
    def add_backlog(self, project: str, task_id: str | None, kind: str, title: str, detail: str = "") -> int:
        if kind not in BACKLOG_KINDS:
            raise OrqError(f"tipo de backlog inválido: {kind}")
        with self.conn:
            cur = self.conn.execute("INSERT INTO backlog(project, task_id, kind, title, detail, created_at) "
                                    "VALUES (?,?,?,?,?,?)", (project, task_id, kind, title[:300], detail[:8000], now()))
        if task_id:
            self.event(task_id, "backlog", f"[{kind}] {title}")
        return int(cur.lastrowid)

    def backlog(self, project: str | None = None, status: str | None = "open") -> list[sqlite3.Row]:
        q, args = "SELECT * FROM backlog WHERE 1=1", []
        if project:
            q += " AND project = ?"; args.append(project)
        if status:
            q += " AND status = ?"; args.append(status)
        return self.conn.execute(q + " ORDER BY id", args).fetchall()

    def backlog_item(self, item_id: int) -> sqlite3.Row:
        row = self.conn.execute("SELECT * FROM backlog WHERE id = ?", (item_id,)).fetchone()
        if row is None:
            raise OrqError(f"no existe el elemento de backlog {item_id}")
        return row

    def resolve_backlog(self, item_id: int, resolution: str, status: str = "resolved") -> None:
        self.backlog_item(item_id)
        with self.conn:
            self.conn.execute("UPDATE backlog SET status = ?, resolution = ?, resolved_at = ? WHERE id = ?",
                              (status, resolution, now(), item_id))

    def task(self, task_id: str, required: bool = True) -> sqlite3.Row | None:
        row = self.conn.execute("SELECT * FROM tasks WHERE id = ?", (task_id,)).fetchone()
        if row is None and required:
            raise OrqError(f"no existe la tarea {task_id}")
        return row

    def add_active(self, task_id: str, seconds: float) -> float:
        with self.conn:
            self.conn.execute("UPDATE tasks SET active_s = active_s + ? WHERE id = ?", (max(seconds, 0.0), task_id))
        row = self.task(task_id, required=False)
        return float(row["active_s"]) if row else 0.0

    def new_task_id(self, title: str) -> str:
        """Id corto y distinguible desde el primer carácter: `<n>-<título>` (`14-crear-contrasena`), con `n` global.

        El número basta para referirse a la tarea en cualquier comando (`orq run 14`). El título ayuda a leerlo."""
        from .profile import slugify

        slug = (slugify(title)[:TASK_ID_SLUG].strip("-") if any(ch.isalnum() for ch in title) else "") or "tarea"
        with self.conn:
            row = self.conn.execute("SELECT value FROM counters WHERE name = 'task'").fetchone()
            n = row["value"] if row else self.conn.execute("SELECT COUNT(*) FROM tasks").fetchone()[0]
            while True:
                n += 1
                if not self.conn.execute("SELECT 1 FROM tasks WHERE id LIKE ? ESCAPE '\\'", (f"{n}-%",)).fetchone():
                    break
            self.conn.execute("INSERT INTO counters(name, value) VALUES ('task', ?) "
                              "ON CONFLICT(name) DO UPDATE SET value = excluded.value", (n,))
        return f"{n}-{slug}"

    def resolve_id(self, ref: str) -> str:
        """Acepta el id completo o solo su número (`14` → `14-crear-contrasena`)."""
        ref = ref.strip()
        if self.task(ref, required=False):
            return ref
        if ref.isdigit():
            rows = self.conn.execute("SELECT id FROM tasks WHERE id LIKE ?", (f"{ref}-%",)).fetchall()
            if len(rows) == 1:
                return rows[0]["id"]
        raise OrqError(f"no existe la tarea {ref}")

    def signals(self, project: str | None = None, limit: int = 20) -> list[sqlite3.Row]:
        """Señales de tareas derivadas. El chat las lee con un comando corto mientras la corrida larga sigue."""
        q = ("SELECT e.ts, e.task_id, e.detail, t.title, t.parent, t.status FROM events e "
             "JOIN tasks t ON t.id = e.task_id WHERE e.detail LIKE 'DERIVADA %'")
        args: list = []
        if project:
            q += " AND t.project = ?"
            args.append(project)
        q += " ORDER BY e.id DESC LIMIT ?"
        args.append(limit)
        return list(reversed(self.conn.execute(q, args).fetchall()))

    def children(self, task_id: str) -> list[sqlite3.Row]:
        return self.conn.execute("SELECT * FROM tasks WHERE parent = ? ORDER BY created_at, rowid", (task_id,)).fetchall()

    def tasks(self, project: str | None = None) -> list[sqlite3.Row]:
        if project:
            return self.conn.execute("SELECT * FROM tasks WHERE project = ? ORDER BY created_at, rowid", (project,)).fetchall()
        return self.conn.execute("SELECT * FROM tasks ORDER BY created_at, rowid").fetchall()

    def cancel(self, task_id: str, reason: str) -> None:
        """Saca la tarea de circulación. `orq run` no la reintenta y `orq gate` ya no la reanuda."""
        row = self.task(task_id)
        if row["status"] in ("done", "aborted"):
            raise OrqError(f"la tarea {task_id} ya está {row['status']}: no se cancela")
        why = reason.strip()
        if not why:
            raise OrqError("cancelar exige el motivo (--reason)")
        self.set_status(task_id, "aborted", why)

    def set_cost(self, task_id: str, cost_usd: float) -> None:
        """Gasto acumulado de la tarea. No escribe evento: el TUI lo lee en cada refresco."""
        with self.conn:
            self.conn.execute("UPDATE tasks SET cost_usd = ? WHERE id = ?", (float(cost_usd), task_id))

    def set_status(self, task_id: str, status: str, detail: str = "", gate: dict | None = None) -> None:
        row = self.task(task_id, required=False)
        with self.conn:
            self.conn.execute("UPDATE tasks SET status = ?, detail = ?, pending_gate = ?, updated_at = ? WHERE id = ?",
                              (status, detail, json.dumps(gate, ensure_ascii=False) if gate else None, now(), task_id))
        self.event(task_id, status, detail)
        if row and row["parent"] and status in (*TERMINAL, "waiting_gate"):
            self.event(task_id, "signal", f"DERIVADA {task_id} {status}: {row['title']}. Padre {row['parent']}.")

    def event(self, task_id: str, kind: str, detail: str = "") -> None:
        with self.conn:
            self.conn.execute("INSERT INTO events(task_id, ts, kind, detail) VALUES (?,?,?,?)",
                              (task_id, now(), kind, detail[:4000]))

    def events(self, task_id: str) -> list[sqlite3.Row]:
        return self.conn.execute("SELECT * FROM events WHERE task_id = ? ORDER BY id", (task_id,)).fetchall()

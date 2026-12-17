"""TUI de solo lectura: proyectos, tareas, gasto, gates pendientes, backlog y eventos, refrescados desde SQLite.

`ensure_running()` lo abre UNA vez en una terminal aparte al arrancar cualquier comando del orquestador (preferencia
`tui_autostart` de `<ORQ_HOME>/settings.toml`; `ORQ_NO_TUI=1` lo desactiva).
"""
from __future__ import annotations

import json
import os
import shutil
import sqlite3
import subprocess
import sys
import time
import tomllib
from datetime import datetime
from pathlib import Path

import tomli_w
from rich import box
from rich.console import Console, Group
from rich.panel import Panel
from rich.table import Table
from rich.text import Text

from . import paths

def _local_hms(ts: str) -> str:
    """Los eventos se guardan en UTC; el panel los muestra en la hora local, igual que su encabezado."""
    try:
        return datetime.fromisoformat(ts).astimezone().strftime("%H:%M:%S")
    except ValueError:
        return ts[11:19]


PID_FILE = "tui.pid"
SETTINGS = "settings.toml"
STATUS_STYLE = {"done": "green", "running": "cyan", "waiting_gate": "yellow", "deferred": "magenta",
                "pending": "blue", "failed": "red", "rejected": "red", "aborted": "red"}
BACKLOG_STYLE = {"critical": "red", "decision": "yellow", "question": "blue", "followup": "cyan", "deferred": "magenta"}


# ---------------------------------------------------------------- preferencias globales

def settings() -> dict:
    f = paths.home() / SETTINGS
    if not f.exists():
        return {"tui_autostart": True}
    with open(f, "rb") as fh:
        return {"tui_autostart": True, **tomllib.load(fh)}


def save_settings(**values) -> None:
    data = {**settings(), **values}
    (paths.home() / SETTINGS).write_text(tomli_w.dumps(data), encoding="utf-8")


# ---------------------------------------------------------------- arranque en otra terminal

def _alive(pid: int) -> bool:
    if pid <= 0:
        return False
    if os.name == "nt":
        import ctypes
        k32 = ctypes.windll.kernel32
        h = k32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
        if not h:
            return False
        code = ctypes.c_ulong()
        ok = k32.GetExitCodeProcess(h, ctypes.byref(code))
        k32.CloseHandle(h)
        return bool(ok) and code.value == 259  # STILL_ACTIVE
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def running() -> bool:
    f = paths.home() / PID_FILE
    try:
        return _alive(int(f.read_text().strip()))
    except (OSError, ValueError):
        return False


def launch_command() -> list[str]:
    """Comando para abrir `python -m orquestador tui` en una terminal nueva, según el sistema."""
    cmd = [sys.executable, "-m", "orquestador", "tui", "--home", str(paths.home())]
    if os.name == "nt":
        wt = shutil.which("wt")
        if wt:
            return [wt, "-w", "new", "--title", "orq tui", *cmd]
        return cmd  # se abre con CREATE_NEW_CONSOLE
    if sys.platform == "darwin":
        script = " ".join(f"'{c}'" for c in cmd)
        return ["osascript", "-e", f'tell application "Terminal" to do script "{script}"']
    for term, flag in (("x-terminal-emulator", "-e"), ("gnome-terminal", "--"), ("konsole", "-e"), ("xterm", "-e")):
        if shutil.which(term):
            return [term, flag, *cmd]
    return []


def ensure_running(env: dict[str, str] | None = None) -> str:
    """Abre el TUI si no está abierto. Devuelve qué hizo (para registrarlo), sin fallar nunca el comando principal."""
    env = dict(os.environ if env is None else env)
    if env.get("ORQ_NO_TUI") == "1" or not settings().get("tui_autostart", True):
        return "desactivado"
    if running():
        return "ya abierto"
    cmd = launch_command()
    if not cmd:
        return "sin terminal gráfica"
    if os.name == "nt":
        # Sin redirigir stdio: wt y CREATE_NEW_CONSOLE heredarían los handles y el TUI escribiría a NUL (ventana negra).
        flags = subprocess.CREATE_NEW_CONSOLE if cmd[0] == sys.executable else subprocess.CREATE_NO_WINDOW
        stdio = {}
    else:
        flags, stdio = 0, {"stdin": subprocess.DEVNULL, "stdout": subprocess.DEVNULL, "stderr": subprocess.DEVNULL}
    try:
        subprocess.Popen(cmd, env=env, creationflags=flags, close_fds=True, **stdio)
    except OSError as e:
        return f"no se pudo abrir: {e}"
    return "abierto"


# ---------------------------------------------------------------- panel

def _ro(db: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(f"file:{db.as_posix()}?mode=ro", uri=True, timeout=5)
    conn.row_factory = sqlite3.Row
    return conn


def _usd(value) -> str:
    try:
        return f"${float(value or 0):.4f}"
    except (TypeError, ValueError):
        return "$0.0000"


def _row_cost(row) -> float:
    try:
        return float(row["cost_usd"] or 0)
    except (IndexError, KeyError, TypeError, ValueError):
        return 0.0


def _spent(conn: sqlite3.Connection, where: str, args: list) -> float:
    cols = {r["name"] for r in conn.execute("PRAGMA table_info(tasks)")}
    if "cost_usd" not in cols:
        return 0.0
    row = conn.execute(f"SELECT COALESCE(SUM(cost_usd), 0) FROM tasks {where}", args).fetchone()
    return float(row[0] or 0)


def snapshot(project: str | None = None) -> dict:
    db = paths.domain_db()
    empty = {"projects": [], "tasks": [], "gates": [], "backlog": [], "events": [], "spent": 0.0}
    if not db.exists():
        return empty
    conn = _ro(db)
    try:
        where, args = ("WHERE project = ?", [project]) if project else ("", [])
        tasks = conn.execute(f"SELECT * FROM tasks {where} ORDER BY updated_at DESC LIMIT 40", args).fetchall()
        gates = [t for t in tasks if t["status"] == "waiting_gate"]
        bwhere = "WHERE status = 'open'" + (" AND project = ?" if project else "")
        backlog = conn.execute(f"SELECT * FROM backlog {bwhere} ORDER BY id DESC LIMIT 30", args).fetchall()
        ewhere = "WHERE task_id IN (SELECT id FROM tasks WHERE project = ?)" if project else ""
        events = conn.execute(f"SELECT * FROM events {ewhere} ORDER BY id DESC LIMIT 15", args).fetchall()
        projects = conn.execute("SELECT * FROM projects ORDER BY slug").fetchall()
        return {"projects": projects, "tasks": tasks, "gates": gates, "backlog": backlog, "events": events,
                "spent": _spent(conn, where, args)}
    finally:
        conn.close()


PANEL_OVERHEAD = 4  # bordes del panel + encabezado y separador de la tabla


def _table(*cols: str) -> Table:
    t = Table(*cols, expand=True, box=box.SIMPLE_HEAD, show_edge=False, pad_edge=False)
    for c in t.columns:
        c.no_wrap = True
        c.overflow = "ellipsis"
    t.columns[-1].ratio = 1
    return t


def _budget(height: int | None, n_gates: int) -> dict[str, int]:
    """Filas por panel para que todo quepa en la terminal (una fila por registro); None = sin límite."""
    if not height:
        return {"gates": 1000, "tasks": 1000, "backlog": 1000, "events": 15}
    free = max(height - 2 - 4 * PANEL_OVERHEAD - 1, 4)  # encabezado + leyenda de colores
    gates = min(n_gates, max(free // 3, 1))
    rest = max(free - max(gates, 1), 3)
    return {"gates": gates, "tasks": max(rest * 2 // 5, 1), "backlog": max(rest * 2 // 5, 1),
            "events": max(rest - 2 * (rest * 2 // 5), 1)}


def _status(value: str) -> Text:
    return Text(value, style=STATUS_STYLE.get(value, ""))


def render(snap: dict, project: str | None = None, height: int | None = None) -> Group:
    lim = _budget(height, len(snap["gates"]))
    header = Text(f"orq · {time.strftime('%H:%M:%S')} · {project or 'todos los proyectos'} · "
                  f"{len(snap['projects'])} proyectos · gasto {_usd(snap.get('spent', 0))} · Ctrl+C para cerrar",
                  style="bold")
    legend = Text.assemble(
        ("hecho ", "green"), ("en curso ", "cyan"), ("gate ", "yellow"),
        ("diferida ", "magenta"), ("pendiente ", "blue"), ("fallo ", "red"))
    t = _table("Tarea", "Título", "Proyecto", "Modo", "Estado", "Padre", "USD", "Detalle")
    for r in snap["tasks"][:lim["tasks"]]:
        style = STATUS_STYLE.get(r["status"], "")
        t.add_row(r["id"], (r["title"] or "").replace("\n", " "), r["project"], r["mode"], _status(r["status"]),
                  r["parent"] or "-", _usd(_row_cost(r)), (r["detail"] or "").replace("\n", " "), style=style)
    g = _table("Tarea", "Gate", "Hash", "Aprobar")
    for r in snap["gates"][:lim["gates"]]:
        gate = json.loads(r["pending_gate"] or "{}")
        h = gate.get("hash", "")[:8]
        crit = bool(gate.get("critical") or gate.get("violations"))
        g.add_row(r["id"], f"GATE-{gate.get('gate', '?')}" + (" CRÍTICO" if crit else ""), h,
                  f"orq gate approve {r['id']} {h}", style="red" if crit else "yellow")
    b = _table("#", "Tipo", "Proyecto", "Tarea", "Título")
    for r in snap["backlog"][:lim["backlog"]]:
        b.add_row(str(r["id"]), Text(r["kind"], style=BACKLOG_STYLE.get(r["kind"], "")), r["project"],
                  r["task_id"] or "-", r["title"].replace("\n", " "), style=BACKLOG_STYLE.get(r["kind"], ""))
    e = _table("Hora", "Tarea", "Evento", "Detalle")
    for r in snap["events"][:lim["events"]]:
        e.add_row(_local_hms(r["ts"]), r["task_id"], _status(r["kind"]), r["detail"].replace("\n", " "))

    def title(name: str, shown: int, total: int) -> str:
        return f"{name} ({total})" if shown >= total else f"{name} ({shown} de {total})"

    return Group(header, legend,
                 Panel(t, title=title("Tareas", lim["tasks"], len(snap["tasks"]))),
                 Panel(g, title=title("Gates pendientes", lim["gates"], len(snap["gates"])), border_style="yellow"),
                 Panel(b, title=title("Backlog abierto", lim["backlog"], len(snap["backlog"])), border_style="magenta"),
                 Panel(e, title="Últimos eventos", border_style="dim"))


def run(project: str | None = None, interval: float = 2.0, once: bool = False) -> None:
    pid = paths.home() / PID_FILE
    pid.write_text(str(os.getpid()))
    try:
        console = Console()
        if once:
            console.print(render(snapshot(project), project))
            return
        # Limpiar y reimprimir en vez de rich.Live: en Windows Terminal (ConPTY) Live puede dejar la ventana en negro.
        while True:
            frame = render(snapshot(project), project, height=console.size.height)
            console.clear()
            console.print(frame)
            time.sleep(interval)
    except KeyboardInterrupt:
        pass
    finally:
        if pid.exists() and pid.read_text().strip() == str(os.getpid()):
            pid.unlink(missing_ok=True)

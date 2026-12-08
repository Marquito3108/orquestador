"""CLI `orq`."""
from __future__ import annotations

import argparse
import getpass
import json
import os
from datetime import datetime
from pathlib import Path

from rich.console import Console
from rich.table import Table

from . import profile as prof
from .adr import AdrStore
from .db import Db
from .errors import OrqError
from . import tui
from .graph import Ctx, autopilot, mermaid, resume, start
from .init import DefaultsAsker, RichAsker, run_init
from .intake import take
from .jira import JiraClient
from .runner import make_runner

console = Console()


def parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="orq", description="Orquestador multiagente agnóstico de stack")
    sub = p.add_subparsers(dest="cmd", required=True)

    i = sub.add_parser("init", help="detecta y configura un proyecto (arquitectura, lenguajes, permisos, modelos)")
    i.add_argument("path", nargs="?", default=".")
    i.add_argument("--yes", action="store_true", help="acepta lo detectado sin preguntar")
    i.add_argument("--force", action="store_true", help="reconfigura un proyecto existente")

    sub.add_parser("projects", help="proyectos configurados")
    s = sub.add_parser("show", help="muestra el perfil de un proyecto")
    s.add_argument("--project")

    t = sub.add_parser("task", help="tareas")
    tsub = t.add_subparsers(dest="tcmd", required=True)
    tn = tsub.add_parser("new")
    tn.add_argument("--project")
    tn.add_argument("--mode", default="verify", choices=list(prof.MODES),
                    help="verify = analiza y propone · supervised = persona aprueba cada gate · full = autónomo")
    tn.add_argument("--title", required=True)
    g = tn.add_mutually_exclusive_group(required=True)
    g.add_argument("--requirement")
    g.add_argument("--file", type=Path)
    tn.add_argument("--id")
    tl = tsub.add_parser("list")
    tl.add_argument("--project")
    te = tsub.add_parser("events")
    te.add_argument("task_id")

    r = sub.add_parser("run", help="ejecuta una tarea hasta terminar o hasta un gate")
    r.add_argument("task_id")

    au = sub.add_parser("auto", help="modo full: ejecuta las tareas full pendientes (y las que el orquestador se lance)")
    au.add_argument("--project")
    au.add_argument("--max", type=int, help="tope de tareas en esta corrida (por defecto gates.max_auto_tasks)")

    b = sub.add_parser("backlog", help="lo que el modo full dejó para decidir")
    bsub = b.add_subparsers(dest="bcmd", required=True)
    bl = bsub.add_parser("list")
    bl.add_argument("--project")
    bl.add_argument("--all", action="store_true", help="incluye resueltos")
    br = bsub.add_parser("resolve")
    br.add_argument("item_id", type=int)
    br.add_argument("--note", default="resuelto")
    bp = bsub.add_parser("promote", help="convierte un elemento en tarea")
    bp.add_argument("item_id", type=int)
    bp.add_argument("--mode", default="supervised", choices=list(prof.MODES))
    bp.add_argument("--requirement", help="decisión o requerimiento final (por defecto, el texto del elemento)")

    gt = sub.add_parser("gate", help="gates pendientes")
    gsub = gt.add_subparsers(dest="gcmd", required=True)
    gs = gsub.add_parser("show")
    gs.add_argument("task_id")
    ga = gsub.add_parser("approve")
    ga.add_argument("task_id")
    ga.add_argument("hash", help="primeros 8+ caracteres del hash mostrado")
    ga.add_argument("--feedback", default="")
    gr = gsub.add_parser("reject")
    gr.add_argument("task_id")
    gr.add_argument("--reason", default="rechazado por la persona")

    a = sub.add_parser("adr", help="ADR del orquestador")
    asub = a.add_subparsers(dest="acmd", required=True)
    al = asub.add_parser("list")
    al.add_argument("--project", help="decisiones del orquestador en ese proyecto (sin él: diseño del orquestador)")
    an = asub.add_parser("new")
    an.add_argument("--project")
    an.add_argument("--title", required=True)
    an.add_argument("--context", required=True)
    an.add_argument("--decision", required=True)
    an.add_argument("--consequences", default="")
    an.add_argument("--status", default="propuesto")
    an.add_argument("--supersedes", type=int)
    ast = asub.add_parser("status")
    ast.add_argument("number", type=int)
    ast.add_argument("status")
    ast.add_argument("--project")

    sub.add_parser("graph", help="grafo LangGraph en Mermaid")

    tu = sub.add_parser("tui", help="panel en vivo: tareas, gates, backlog y eventos")
    tu.add_argument("--project")
    tu.add_argument("--once", action="store_true", help="imprime una vez y sale")
    tu.add_argument("--autostart", choices=["on", "off"], help="abrirlo solo al usar el orquestador")
    tu.add_argument("--home", help=argparse.SUPPRESS)  # la terminal nueva no hereda ORQ_HOME

    j = sub.add_parser("jira", help="Jira del proyecto")
    jsub = j.add_subparsers(dest="jcmd", required=True)
    jt = jsub.add_parser("test", help="prueba la conexión (solo lectura)")
    jt.add_argument("--project")
    ji = jsub.add_parser("inbox", help="tickets del JQL del proyecto")
    ji.add_argument("--project")
    jk = jsub.add_parser("take", help="crea una tarea desde un ticket")
    jk.add_argument("key")
    jk.add_argument("--project")
    jk.add_argument("--mode", default="verify", choices=list(prof.MODES))
    p.add_argument("--no-tui", action="store_true", help="no abrir el TUI en otra terminal")
    return p


def _ctx(task_id: str, db: Db) -> Ctx:
    row = db.task(task_id)
    profile = prof.load_slug(row["project"])
    return Ctx(profile, make_runner(profile), db)


def _report(res: dict, task_id: str) -> None:
    v = res["values"]
    if res["gate"]:
        gate = res["gate"]
        console.print(f"[yellow]⏸ GATE-{gate['gate']}[/] pendiente en {task_id} — hash [bold]{gate['hash'][:8]}[/]")
        _print_gate(gate)
        console.print(f"Aprobar: orq gate approve {task_id} {gate['hash'][:8]}   ·   Rechazar: orq gate reject {task_id}")
        return
    color = {"done": "green", "deferred": "yellow"}.get(res["status"], "red")
    console.print(f"[{color}]{res['status']}[/] {task_id}: {v.get('detail', '')}")
    if v.get("plan") and v.get("mode") == "verify":
        _print_plan(v["plan"])
    for child in v.get("spawned", []):
        console.print(f"  ↳ tarea lanzada por el orquestador: {child}")
    for c in v.get("commits", []):
        console.print(f"Commit {c['sha'][:10]} en {c['branch']} ({c['repo']}, {v.get('workdir')})")
    if v.get("review", {}).get("parts", 1) > 1:
        r = v["review"]
        console.print(f"Revisión en {r['parts']} partes sobre {r['files']} archivos")
    if v.get("adr"):
        console.print(f"ADR propuesto: {v['adr']}")


def _print_plan(plan: dict) -> None:
    console.print(f"[bold]Plan[/] (riesgo {plan.get('risk')}): {plan.get('summary', '')}")
    for s in plan.get("steps", []):
        console.print(f"  • {s}")
    console.print("  Archivos: " + (", ".join(plan.get("files", [])) or "-"))
    for q in plan.get("questions", []):
        console.print(f"  [yellow]? {q}[/]")
    for a in plan.get("assumptions", []):
        console.print(f"  [dim]supuesto: {a}[/]")
    for f in plan.get("followups", []):
        console.print(f"  → {f.get('title')}" + (" (requiere decisión)" if f.get("needs_decision") else ""))
    if plan.get("adr", {}).get("needed"):
        console.print(f"  ADR: {plan['adr'].get('title')}")


def _print_gate(gate: dict) -> None:
    if gate.get("plan"):
        _print_plan(gate["plan"])
    for w in gate.get("critical", []):
        console.print(f"  [bold red]CRÍTICO: {w}[/]")
    for w in gate.get("warnings", []) + gate.get("violations", []):
        console.print(f"  [red]! {w}[/]")
    for c in gate.get("checks", []):
        console.print(f"  {'✔' if c['ok'] else '✘'} {c['component']} {c['kind']}: {c['cmd']}")
    if gate.get("review"):
        console.print(f"  Revisión: {gate['review'].get('summary', '')}")
    if gate.get("changed"):
        console.print("  Cambios: " + ", ".join(gate["changed"]))
    if gate.get("reason"):
        console.print(f"  Motivo: {gate['reason']}")
    if gate.get("feedback"):
        console.print(f"  Observaciones:\n{gate['feedback']}")


def _show_profile(p: prof.ProjectProfile) -> None:
    console.rule(f"[bold]{p.name}[/] ({p.slug})")
    console.print(f"Raíz: {p.root}\nArquitectura: {p.architecture} {p.architecture_notes}\nLenguajes: {', '.join(p.languages)}")
    t = Table("Componente", "Ruta", "Tipo", "Lenguajes", "Comandos")
    for c in p.components:
        t.add_row(c.name, c.path, c.kind, ", ".join(c.languages), "; ".join(f"{k}: {v}" for k, v in c.commands.items()))
    console.print(t)
    perms = p.permissions
    console.print(f"Permisos ({perms.profile}): modos {', '.join(perms.modes)}; git {perms.git}; red {perms.network}")
    console.print(f"  escritura {perms.write_paths}\n  protegido {perms.protected_paths}\n  secreto {perms.secret_paths}")
    console.print(f"  comandos {perms.allowed_commands} ({'con argumentos' if perms.command_prefixes else 'exactos'})")
    console.print(f"Modelos: {p.models.runner} · plan {p.models.planner} · impl {p.models.implementer} · rev {p.models.reviewer}")
    console.print(f"Límites: reintentos {p.gates.max_retries} · tareas automáticas por corrida {p.gates.max_auto_tasks} "
                  f"· timeout de comandos {p.gates.command_timeout_s}s")
    push = (f"sube a {p.workspace.remote} en {', '.join(perms.push_modes)}" if perms.git == "push_branch"
            else "no sube cambios")
    console.print(f"Espacio: {p.workspace.isolation} (base {p.workspace.base_branch or 'rama actual'}) · {push}")
    j = p.jira
    console.print(f"Jira: {f'{j.host} ({j.write}), auto: etiqueta {j.auto_label!r} en modo {j.auto_mode}' if j.enabled else 'no'}")


NO_AUTOSTART = {"tui", "graph"}


def main(argv: list[str] | None = None) -> int:
    args = parser().parse_args(argv)
    if getattr(args, "home", None):
        os.environ["ORQ_HOME"] = args.home
    if args.cmd not in NO_AUTOSTART and not args.no_tui:
        if tui.ensure_running() == "abierto":
            console.print("[dim]TUI abierto en otra terminal (python -m orquestador tui --autostart off para no abrirlo solo)[/]")
    db = Db()
    try:
        return _dispatch(args, db)
    except OrqError as e:
        console.print(f"[red]Error:[/] {e}")
        return 1
    finally:
        db.close()


def _dispatch(args, db: Db) -> int:
    if args.cmd == "init":
        ask = DefaultsAsker() if args.yes else RichAsker(console)
        run_init(Path(args.path), ask, console, force=args.force)
    elif args.cmd == "projects":
        t = Table("Proyecto", "Arquitectura", "Lenguajes", "Permisos", "Raíz")
        for p in prof.list_profiles():
            t.add_row(p.slug, p.architecture, ", ".join(p.languages), p.permissions.profile, p.root)
        console.print(t)
    elif args.cmd == "show":
        _show_profile(prof.resolve(args.project))
    elif args.cmd == "task":
        return _task(args, db)
    elif args.cmd == "run":
        _report(start(_ctx(args.task_id, db), args.task_id), args.task_id)
    elif args.cmd == "auto":
        p = prof.resolve(args.project)
        ran = autopilot(Ctx(p, make_runner(p), db), args.max, on_result=lambda tid, res: _report(res, tid))
        if not ran:
            console.print(f"No hay tareas full pendientes en {p.slug}.")
        _print_backlog(db.backlog(p.slug))
    elif args.cmd == "backlog":
        return _backlog(args, db)
    elif args.cmd == "gate":
        return _gate(args, db)
    elif args.cmd == "adr":
        return _adr(args)
    elif args.cmd == "graph":
        print(mermaid())
    elif args.cmd == "tui":
        if args.autostart:
            tui.save_settings(tui_autostart=args.autostart == "on")
            console.print(f"Apertura automática del TUI: {args.autostart}")
            return 0
        tui.run(args.project, once=args.once)
    elif args.cmd == "jira":
        return _jira(args, db)
    return 0


def _jira(args, db: Db) -> int:
    p = prof.resolve(args.project)
    client = JiraClient(p.jira)
    if args.jcmd == "test":
        console.print(f"Conectado a {p.jira.host} como {client.myself()} (permiso del orquestador: {p.jira.write})")
    elif args.jcmd == "inbox":
        t = Table("Clave", "Estado", "Etiquetas", "Resumen", "Tarea")
        for i in client.search():
            task = db.task_for_jira(p.slug, i.key)
            t.add_row(i.key, i.status, ", ".join(i.labels), i.summary[:70], task["id"] + f" ({task['status']})" if task else "-")
        console.print(t)
    elif args.jcmd == "take":
        db.upsert_project(p.slug, p.name, p.root, str(prof.paths.profile_path(p.slug)))
        task_id = take(db, p, client, args.key.upper(), args.mode)
        console.print(f"Tarea [bold]{task_id}[/] creada desde {args.key.upper()} ({args.mode}). Ejecuta: orq run {task_id}")
    return 0


def _task(args, db: Db) -> int:
    if args.tcmd == "new":
        p = prof.resolve(args.project)
        if args.mode not in p.permissions.modes:
            raise OrqError(f"el proyecto {p.slug} no permite el modo {args.mode} (permitidos: {', '.join(p.permissions.modes)})")
        req = args.file.read_text(encoding="utf-8") if args.file else args.requirement
        task_id = args.id or f"T-{datetime.now():%Y%m%d-%H%M%S}-{prof.slugify(args.title)[:20]}"
        db.upsert_project(p.slug, p.name, p.root, str(prof.paths.profile_path(p.slug)))
        db.create_task(task_id, p.slug, args.title, req, args.mode)
        console.print(f"Tarea [bold]{task_id}[/] creada ({p.slug}, {args.mode}). Ejecuta: orq run {task_id}")
    elif args.tcmd == "list":
        t = Table("Tarea", "Proyecto", "Modo", "Estado", "Detalle")
        for r in db.tasks(args.project):
            t.add_row(r["id"], r["project"], r["mode"], r["status"], r["detail"][:80])
        console.print(t)
    elif args.tcmd == "events":
        for e in db.events(args.task_id):
            console.print(f"{e['ts']} [cyan]{e['kind']}[/] {e['detail'][:300]}")
    return 0


def _gate(args, db: Db) -> int:
    row = db.task(args.task_id)
    if args.gcmd == "show":
        if row["status"] != "waiting_gate":
            console.print(f"{args.task_id} no espera ningún gate (estado {row['status']})")
            return 0
        gate = json.loads(row["pending_gate"])
        console.print(f"GATE-{gate['gate']} — hash [bold]{gate['hash'][:8]}[/]")
        _print_gate(gate)
        return 0
    by = getpass.getuser()
    decision = ({"decision": "approve", "hash": args.hash, "by": by, "feedback": args.feedback}
                if args.gcmd == "approve" else {"decision": "reject", "hash": "", "by": by, "reason": args.reason})
    _report(resume(_ctx(args.task_id, db), args.task_id, decision), args.task_id)
    return 0


def _print_backlog(rows) -> None:
    if not rows:
        console.print("Backlog vacío.")
        return
    t = Table("#", "Tipo", "Estado", "Tarea", "Título")
    for r in rows:
        t.add_row(str(r["id"]), r["kind"], r["status"], r["task_id"] or "-", r["title"])
    console.print(t)


def _backlog(args, db: Db) -> int:
    if args.bcmd == "list":
        _print_backlog(db.backlog(args.project, None if args.all else "open"))
    elif args.bcmd == "resolve":
        db.resolve_backlog(args.item_id, args.note)
        console.print(f"Elemento {args.item_id} resuelto.")
    elif args.bcmd == "promote":
        item = db.backlog_item(args.item_id)
        p = prof.load_slug(item["project"])
        if args.mode not in p.permissions.modes:
            raise OrqError(f"el proyecto {p.slug} no permite el modo {args.mode}")
        task_id = f"T-{datetime.now():%Y%m%d-%H%M%S}-{prof.slugify(item['title'])[:20]}"
        req = args.requirement or f"{item['title']}\n\n{item['detail']}"
        db.create_task(task_id, p.slug, item["title"], req, args.mode, parent=item["task_id"])
        db.resolve_backlog(args.item_id, f"convertido en {task_id}", status="promoted")
        console.print(f"Tarea [bold]{task_id}[/] creada ({args.mode}). Ejecuta: orq run {task_id}")
    return 0


def _adr(args) -> int:
    store = AdrStore.for_project(args.project) if getattr(args, "project", None) else AdrStore.orchestrator()
    if args.acmd == "list":
        t = Table("ADR", "Estado", "Título")
        for a in store.list():
            t.add_row(f"{a.number:04d}", a.status, a.title)
        console.print(t)
        console.print(f"[dim]{store.dir}[/]")
    elif args.acmd == "new":
        a = store.create(args.title, args.context, args.decision, args.consequences, args.status,
                         supersedes=args.supersedes)
        console.print(f"ADR {a.number:04d} creado: {a.path}")
    elif args.acmd == "status":
        a = store.set_status(args.number, args.status)
        console.print(f"ADR {a.number:04d} → {a.status}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

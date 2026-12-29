"""CLI `orq`."""
from __future__ import annotations

import argparse
import getpass
import json
import os
from pathlib import Path

from rich.console import Console
from rich.table import Table

from . import profile as prof
from . import adr as adr_mod
from . import paths
from .adr import AdrStore, ProjectAdrs
from .db import Db
from .errors import OrqError
from . import tui
from .graph import Ctx, autopilot, continue_full, mermaid, resume, start
from . import workspace as ws
from .init import DefaultsAsker, RichAsker, run_init
from . import capture_flow, code_graph, design, lucene_index, stack
from .intake import take
from .jira import JiraClient
from .prompts import normalize_plan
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
    ix = sub.add_parser("index", help="reconstruye el índice Lucene de los documentos declarados en el perfil")
    ix.add_argument("--project")
    ix.add_argument("--query", help="busca en el índice y muestra los trozos")
    mp = sub.add_parser("map", help="mapa de código Graphify (ADR 0018): construye o consulta el grafo bajo ORQ_HOME")
    mp.add_argument("--project")
    mp.add_argument("--force", action="store_true", help="reconstruye aunque el stamp no haya cambiado")
    mp.add_argument("--query", help="pregunta al grafo (BFS acotado) y muestra el resultado")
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
    tn.add_argument("--plan-file", type=Path,
                    help="plan JSON ya pensado (p. ej. por Opus en el chat): no se llama al planificador; pasa igual por "
                         "las verificaciones críticas y, en supervised, por el GATE-PLAN")
    tl = tsub.add_parser("list")
    tl.add_argument("--project")
    te = tsub.add_parser("events")
    te.add_argument("task_id")
    ts = tsub.add_parser("status", help="estado y último aviso de una tarea; sale enseguida")
    ts.add_argument("task_id")
    tr_ = tsub.add_parser("report", help="evidencia de cierre [V]/[S]: comandos, ids trazados y qué quedó hecho")
    tr_.add_argument("task_id")
    tr_.add_argument("--json", action="store_true", help="la evidencia en JSON en vez de Markdown")
    tc = tsub.add_parser("cancel", help="marca la tarea como aborted; conserva un worktree con cambios")
    tc.add_argument("task_id")
    tc.add_argument("--reason", required=True)
    tc.add_argument("--discard-worktree", action="store_true", help="retira el worktree aun con cambios sin commit")

    sg = sub.add_parser("signals", help="señales de derivadas: creada, en curso y estado final (done, failed, deferred…)")
    sg.add_argument("--project")
    sg.add_argument("--limit", type=int, default=20)
    r = sub.add_parser("run", help="ejecuta una tarea, reintenta una failed y reabre una deferred en su worktree")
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
    gs.add_argument("--json", action="store_true", help="imprime solo el plan en JSON (para editarlo y usar `gate edit`)")
    gs.add_argument("--out", type=Path, help="con --json: escribe el plan en este archivo (UTF-8)")
    ga = gsub.add_parser("approve")
    ga.add_argument("task_id")
    ga.add_argument("hash", help="primeros 8+ caracteres del hash mostrado")
    ga.add_argument("--feedback", default="")
    ga.add_argument("--accept-adr", action="append", default=[],
                    help="GATE-CIERRE: ADR del proyecto que esta aprobación deja aceptado")
    gr = gsub.add_parser("reject")
    gr.add_argument("task_id")
    gr.add_argument("--reason", default="rechazado por la persona")
    gc = gsub.add_parser("continue", help="solo full: el chat anota el motivo en el backlog y la tarea sigue")
    gc.add_argument("task_id")
    gc.add_argument("hash")
    gc.add_argument("--reason", required=True)
    gv = gsub.add_parser("revise", help="GATE-PLAN: el planificador rehace el plan con tus observaciones")
    gv.add_argument("task_id")
    gv.add_argument("hash")
    gv.add_argument("--feedback", required=True)
    ge = gsub.add_parser("edit", help="GATE-PLAN: reemplaza el plan por uno editado; vuelve al gate con hash nuevo")
    ge.add_argument("task_id")
    ge.add_argument("hash")
    ge.add_argument("--plan-file", type=Path, required=True)

    a = sub.add_parser("adr", help="ADR: sin --project los de diseño del orquestador; con --project los del proyecto, que "
                                   "viven en docs/adr de sus repos (ADR 0036)")
    asub = a.add_subparsers(dest="acmd", required=True)
    al = asub.add_parser("list")
    al.add_argument("--project", help="ADR del proyecto, leídos de la rama base de cada repo; sin él: diseño del orquestador")
    an = asub.add_parser("new", help="escribe el ADR en el checkout del usuario (con --project) y lo deja sin commit")
    an.add_argument("--project")
    an.add_argument("--component", help="con --project: componente-repo donde se guarda (por omisión, el principal)")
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
    am = asub.add_parser("migrate", help="copia al repo los ADR que un proyecto tenía en ORQ_HOME/adr/<slug> (antes del "
                                        "ADR 0036); no hace commit")
    am.add_argument("--project", required=True)
    am.add_argument("--component", help="componente-repo de destino (por omisión, el principal)")
    am.add_argument("--from", dest="source", type=Path, help="carpeta de origen (por omisión ORQ_HOME/adr/<slug>)")

    le = sub.add_parser("lessons", help="lecciones del proyecto: reglas que salieron de errores de los agentes")
    lsub = le.add_subparsers(dest="lcmd", required=True)
    for name, help_ in (("list", "lecciones guardadas"), ("add", "agrega una lección escrita por una persona"),
                        ("clear", "las borra todas")):
        lp = lsub.add_parser(name, help=help_)
        lp.add_argument("--project")
        if name == "add":
            lp.add_argument("text")

    de = sub.add_parser("design", help="diseño de referencia del proyecto: versión, pantallas y cuáles no tienen imagen")
    de.add_argument("--project")
    de.add_argument("--check", action="store_true", help="prueba captura en un checkout limpio de la base configurada")

    sk = sub.add_parser("stack", help="pila de pruebas e2e del perfil ([stack], ADR 0043): levantar, bajar o ver el estado")
    sk.add_argument("action", choices=["up", "down", "status"])
    sk.add_argument("--project")

    sub.add_parser("graph", help="grafo LangGraph en Mermaid")

    tu = sub.add_parser("tui", help="panel en vivo: tareas, gasto, gates, backlog y eventos")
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


def _progress(task_id: str, message: str) -> None:
    """Línea inmediata. Un run largo, en segundo plano, tiene que ir diciendo en qué va: si no, el chat se queda mudo."""
    print(f"{task_id} · {message}", flush=True)


def _ctx(task_id: str, db: Db) -> Ctx:
    row = db.task(task_id)
    profile = prof.load_slug(row["project"])
    return Ctx(profile, make_runner(profile), db, progress=_progress)


def _report(res: dict, task_id: str, db: Db | None = None) -> None:
    v = res["values"]
    if res["gate"]:
        gate = res["gate"]
        console.print(f"[yellow]⏸ GATE-{gate['gate']}[/] pendiente en {task_id} — hash [bold]{gate['hash'][:8]}[/]")
        _print_gate(gate)
        h = gate["hash"][:8]
        console.print(f"Aprobar: orq gate approve {task_id} {h}   ·   Rechazar: orq gate reject {task_id}")
        if gate["gate"] == "PLAN":
            console.print(f"Otro plan: orq gate revise {task_id} {h} --feedback \"...\"   ·   "
                          f"Editarlo: orq gate show {task_id} --json --out plan.json; "
                          f"orq gate edit {task_id} {h} --plan-file plan.json")
        return
    color = {"done": "green", "deferred": "yellow"}.get(res["status"], "red")
    console.print(f"[{color}]{res['status']}[/] {task_id}: {v.get('detail', '')}")
    if v.get("plan") and v.get("mode") == "verify":
        _print_plan(v["plan"])
    for child in v.get("spawned") or []:
        title = db.task(child)["title"] if db else ""
        print(f"DERIVADA {child} creada — {title}. Sigue en esta corrida; orq signals dice cuándo entra en curso.", flush=True)
    for c in v.get("commits", []):
        console.print(f"Commit {c['sha'][:10]} en {c['branch']} ({c['repo']}, {v.get('workdir')})")
    if v.get("review", {}).get("parts", 1) > 1:
        r = v["review"]
        console.print(f"Revisión en {r['parts']} partes sobre {r['files']} archivos")
    if v.get("adr"):
        console.print(f"ADR propuesto: {v['adr']}")
    if v.get("evidence"):
        console.print(f"Evidencia: {v['evidence']}  ·  orq task report {task_id}")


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
    if plan.get("traces"):
        console.print("  Trazas: " + ", ".join(f"{t['id']}→{t.get('how')}" for t in plan["traces"]))
    if plan.get("screens"):
        console.print("  Pantallas: " + ", ".join(plan["screens"]))
    if plan.get("adr", {}).get("needed"):
        console.print(f"  ADR: {plan['adr'].get('title')}")


def _print_gate(gate: dict) -> None:
    if gate.get("plan"):
        if gate.get("plan_by", "planner") != "planner" or gate.get("round"):
            console.print(f"  [dim]plan de {gate.get('plan_by')} · vuelta {gate.get('round', 0)} · "
                          f"quedan {gate.get('revisions_left')} revisiones[/]")
        _print_plan(gate["plan"])
    for w in gate.get("critical", []):
        console.print(f"  [bold red]CRÍTICO: {w}[/]")
    for w in gate.get("warnings", []) + gate.get("violations", []):
        console.print(f"  [red]! {w}[/]")
    for c in gate.get("checks", []):
        mark = "✔" if c["ok"] else ("⚠" if c.get("advisory") else "✘")
        console.print(f"  {mark} {c['component']} {c['kind']}: {c['cmd']}")
    if gate.get("review"):
        console.print(f"  Revisión: {gate['review'].get('summary', '')}")
        for tid, v in (gate["review"].get("traces") or {}).items():
            console.print(f"    {tid}: {v['verdict']}" + (f" — {v['note']}" if v.get("note") else ""))
    if gate.get("security"):
        console.print(f"  Seguridad: {gate['security'].get('summary', '')}")
    if gate.get("visual"):
        v = gate["visual"]
        console.print(f"  Diseño ({v['ref']}): {len(v['compared'])} pantalla(s) comparadas"
                      + (f" — {v['summary']}" if v.get("summary") else "") + (f"\n    capturas en {v['out']}" if v.get("out") else ""))
        for x in v.get("by_spec", []):
            console.print(f"    por la spec: {x}")
    if gate.get("changed"):
        console.print("  Cambios: " + ", ".join(gate["changed"]))
    if gate.get("gate") == "CIERRE" and gate.get("merge"):
        console.print("  Al aprobar se fusiona orq/<tarea> a la rama base con --no-ff.")
    for adr in gate.get("adrs") or []:
        console.print(f"  ADR pendiente: {adr}")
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
    console.print(f"Modelos ({p.models.preset}): {p.models.runner} · plan {p.models.planner} · "
                  f"po {p.models.po} · impl {p.models.implementer} · rev {p.models.reviewer} · "
                  f"seg {p.models.security}")
    console.print(f"Límites: reintentos {p.gates.max_retries} · tareas automáticas por corrida {p.gates.max_auto_tasks} "
                  f"· timeout de comandos {p.gates.command_timeout_s}s")
    per_role = ", ".join(f"{k} {v}s" for k, v in p.models.timeouts.items())
    console.print(f"Tiempo: tope por agente {p.models.timeout_s}s" + (f" ({per_role})" if per_role else "")
                  + f" · continúa {p.models.timeout_retries} vez/veces si se corta · por tarea "
                  + (f"{p.gates.max_task_minutes} min activos" if p.gates.max_task_minutes else "sin tope"))
    push = (f"sube a {p.workspace.remote} en {', '.join(perms.push_modes)}" if perms.git == "push_branch"
            else "no sube cambios")
    console.print(f"Espacio: {p.workspace.isolation} (base {p.workspace.base_branch or 'rama actual'}) · {push}")
    j = p.jira
    console.print(f"Jira: {f'{j.host} ({j.write}), auto: etiqueta {j.auto_label!r} en modo {j.auto_mode}' if j.enabled else 'no'}")
    console.print("Índice Lucene: " + (", ".join(p.corpus) or "sin documentos declarados")
                  + (f" · excluye {', '.join(p.corpus_exclude)}" if p.corpus_exclude else ""))
    t, q = p.trace, p.quality
    ids = (f"patrón `{t.id_pattern}`" if t.id_pattern else f"prefijos {', '.join(t.prefixes)}") if t.pattern() else "no"
    console.print(f"Trazabilidad: {ids}" + (f" (con prueba: {', '.join(t.test_prefixes)})" if t.test_prefixes else ""))
    console.print(f"Calidad: e2e {'contra el backend real' if q.real_backend_e2e else 'libre'} · anchos "
                  f"{', '.join(map(str, q.viewports)) or 'los que soporte el producto'} · interfaz en "
                  f"{q.ui_language or 'su idioma actual'} · consultivos {', '.join(q.advisory_checks) or 'ninguno'}")
    cg = p.code_graph
    if cg.enabled:
        console.print(f"Mapa de código: sí (excluir pruebas: {'sí' if cg.exclude_tests else 'no'}"
                      + (f"; ignore extra: {', '.join(cg.ignore)}" if cg.ignore else "") + ")")
    else:
        console.print("Mapa de código: no")
    d = p.design
    console.print(f"Diseño de referencia: {d.source} en {d.ref} ({', '.join(c.name for c in design.components(p)) or 'sin componentes'})"
                  if d.source else "Diseño de referencia: no")
    for line in ProjectAdrs(p).describe():
        console.print(line)


NO_AUTOSTART = {"tui", "graph"}


def main(argv: list[str] | None = None) -> int:
    args = parser().parse_args(argv)
    if getattr(args, "home", None):
        os.environ["ORQ_HOME"] = args.home
    machine_output = getattr(args, "json", False) and not getattr(args, "out", None)
    if args.cmd not in NO_AUTOSTART and not args.no_tui and not machine_output:
        if tui.ensure_running() == "abierto":
            console.print("[dim]TUI abierto en otra terminal (python -m orquestador tui --autostart off para no abrirlo solo)[/]")
    db = Db()
    try:
        if getattr(args, "task_id", None):  # `orq run 14` vale igual que el id completo
            args.task_id = db.resolve_id(args.task_id)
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
    elif args.cmd == "index":
        p = prof.resolve(args.project)
        docs = lucene_index.sync(p)
        console.print(f"Indexados {len(docs)} documento(s) en {lucene_index.paths.index_dir(p.slug)}")
        for rel in docs:
            console.print(f"  {rel}")
        if not docs:
            console.print("Nada que indexar: declara rutas en `corpus` del perfil.")
        if args.query:
            for hit in lucene_index.search(p, args.query):
                console.print(f"[cyan]{hit['path']}[/] {hit['snippet']}")
    elif args.cmd == "map":
        p = prof.resolve(args.project)
        if not p.code_graph.enabled:
            console.print("Mapa deshabilitado en el perfil. Actívalo en `orq init --force` o edita `[code_graph]` "
                          f"en {prof.paths.profile_path(p.slug)}.")
            return 1
        info = code_graph.sync(p, force=args.force)
        console.print(f"Grafo: {info.get('nodes', 0)} nodos, {info.get('edges', 0)} edges"
                      + (" (cache)" if info.get("cached") else "") + f" → {info.get('path')}")
        if args.query:
            console.print(code_graph.query(p, args.query))
    elif args.cmd == "task":
        return _task(args, db)
    elif args.cmd == "signals":
        rows = db.signals(args.project, args.limit)
        if not rows:
            print("sin señales", flush=True)
        for e in rows:
            print(f"{e['ts']} {e['detail']}", flush=True)
    elif args.cmd == "run":
        _report(start(_ctx(args.task_id, db), args.task_id), args.task_id, db)
    elif args.cmd == "auto":
        p = prof.resolve(args.project)
        ran = autopilot(Ctx(p, make_runner(p), db, progress=_progress), args.max,
                        on_result=lambda tid, res: _report(res, tid, db))
        if not ran:
            console.print(f"No hay tareas full pendientes en {p.slug}.")
        _print_backlog(db.backlog(p.slug))
    elif args.cmd == "backlog":
        return _backlog(args, db)
    elif args.cmd == "gate":
        return _gate(args, db)
    elif args.cmd == "adr":
        return _adr(args, db)
    elif args.cmd == "design":
        return _design(args)
    elif args.cmd == "lessons":
        return _lessons(args)
    elif args.cmd == "stack":
        return _stack(args)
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


def _lessons(args) -> int:
    from . import lessons

    p = prof.resolve(args.project)
    if args.lcmd == "list":
        rows = lessons.all_(p.slug)
        if not rows:
            console.print(f"{p.slug} no tiene lecciones todavía.")
        for i, r in enumerate(rows, 1):
            print(f"{i}. {r['text']}  [{r['origin']}, {r['ts']}]", flush=True)
    elif args.lcmd == "add":
        added = lessons.add(p.slug, [args.text], origin="persona")
        console.print("Lección guardada." if added else "No se guardó: está vacía, es muy corta o ya existe.")
    else:
        console.print(f"{lessons.clear(p.slug)} lección(es) borradas de {p.slug}.")
    return 0


def _task(args, db: Db) -> int:
    if args.tcmd == "new":
        p = prof.resolve(args.project)
        if args.mode not in p.permissions.modes:
            raise OrqError(f"el proyecto {p.slug} no permite el modo {args.mode} (permitidos: {', '.join(p.permissions.modes)})")
        req = args.file.read_text(encoding="utf-8") if args.file else args.requirement
        plan = normalize_plan(_read_json(args.plan_file)) if args.plan_file else None
        task_id = args.id or db.new_task_id(args.title)
        db.upsert_project(p.slug, p.name, p.root, str(prof.paths.profile_path(p.slug)))
        db.create_task(task_id, p.slug, args.title, req, args.mode, plan=plan)
        console.print(f"Tarea [bold]{task_id}[/] creada ({p.slug}, {args.mode}). Ejecuta: orq run {task_id}")
    elif args.tcmd == "list":
        t = Table("Tarea", "Proyecto", "Modo", "Estado", "Detalle")
        for r in db.tasks(args.project):
            t.add_row(r["id"], r["project"], r["mode"], r["status"], r["detail"][:80])
        console.print(t)
    elif args.tcmd == "events":
        for e in db.events(args.task_id):
            console.print(f"{e['ts']} [cyan]{e['kind']}[/] {e['detail'][:300]}")
    elif args.tcmd == "status":
        row = db.task(args.task_id)
        events = db.events(args.task_id)
        last = events[-1] if events else None
        print(f"{row['id']} {row['status']} {row['detail']}", flush=True)
        print(f"título {row['title']} · tiempo activo {float(row['active_s'] or 0) / 60:.1f} min · "
              f"${float(row['cost_usd'] or 0):.4f}", flush=True)
        if last:
            print(f"último {last['ts']} {last['kind']} {str(last['detail'])[:240]}", flush=True)
        for child in db.children(args.task_id):
            print(f"DERIVADA {child['id']} {child['status']} {child['title']}", flush=True)
    elif args.tcmd == "report":
        row = db.task(args.task_id)
        base = prof.paths.evidence_dir(row["project"]) / args.task_id
        f = base.with_suffix(".json" if args.json else ".md")
        if not f.is_file():
            raise OrqError(f"la tarea {args.task_id} no tiene evidencia todavía: se escribe al cerrar (done o deferred)")
        print(f.read_text(encoding="utf-8"), flush=True)
    elif args.tcmd == "cancel":
        before = db.task(args.task_id)["status"]
        db.cancel(args.task_id, args.reason)
        console.print(f"Tarea [bold]{args.task_id}[/] cancelada. run y gate ya no la reanudan.")
        if before == "running":
            console.print("El worktree se queda: esa corrida todavía lo está usando.")
        else:
            row = db.task(args.task_id)
            profile = prof.load_slug(row["project"])
            if ws.retire(profile, args.task_id, discard=args.discard_worktree):
                console.print("Worktree retirado.")
            elif ws.task_worktree(profile.slug, args.task_id).exists():
                console.print("Worktree conservado: tiene cambios sin commit.")
    return 0


def _gate(args, db: Db) -> int:
    row = db.task(args.task_id)
    if args.gcmd == "show":
        if row["status"] != "waiting_gate":
            extra = f" `orq run {args.task_id}` la reabre en su worktree." if row["status"] == "deferred" else ""
            console.print(f"{args.task_id} no espera ningún gate (estado {row['status']}).{extra}")
            return 0
        gate = json.loads(row["pending_gate"])
        if args.json:
            if not gate.get("plan"):
                raise OrqError(f"GATE-{gate['gate']} no tiene plan que editar")
            text = json.dumps(gate["plan"], ensure_ascii=False, indent=2)
            if args.out:
                args.out.write_text(text + "\n", encoding="utf-8")
                console.print(f"Plan de {args.task_id} en {args.out} (hash {gate['hash'][:8]})")
            else:
                print(text)
            return 0
        console.print(f"GATE-{gate['gate']} — hash [bold]{gate['hash'][:8]}[/]")
        _print_gate(gate)
        return 0
    by = getpass.getuser()
    if args.gcmd == "approve":
        decision = {"decision": "approve", "hash": args.hash, "by": by, "feedback": args.feedback,
                    "accept_adr": args.accept_adr}
    elif args.gcmd == "revise":
        decision = {"decision": "revise", "hash": args.hash, "by": by, "feedback": args.feedback}
    elif args.gcmd == "edit":
        decision = {"decision": "edit", "hash": args.hash, "by": by, "plan": _read_json(args.plan_file)}
    elif args.gcmd == "continue":
        _report(continue_full(_ctx(args.task_id, db), args.task_id,
                              {"hash": args.hash, "reason": args.reason, "by": f"chat:{by}"}), args.task_id)
        return 0
    else:
        decision = {"decision": "reject", "hash": "", "by": by, "reason": args.reason}
    _report(resume(_ctx(args.task_id, db), args.task_id, decision), args.task_id)
    return 0


def _read_json(path: Path) -> object:
    try:
        raw = path.read_bytes()
        # `>` en Windows PowerShell 5 escribe UTF-16 con BOM
        text = raw.decode("utf-16") if raw[:2] in (b"\xff\xfe", b"\xfe\xff") else raw.decode("utf-8-sig")
        return json.loads(text)
    except (OSError, UnicodeDecodeError) as e:
        raise OrqError(f"no se pudo leer {path}: {e}") from e
    except json.JSONDecodeError as e:
        raise OrqError(f"{path} no es JSON válido: {e}") from e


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
        task_id = db.new_task_id(item["title"])
        req = args.requirement or f"{item['title']}\n\n{item['detail']}"
        db.create_task(task_id, p.slug, item["title"], req, args.mode, parent=item["task_id"])
        db.resolve_backlog(args.item_id, f"convertido en {task_id}", status="promoted")
        console.print(f"Tarea [bold]{task_id}[/] creada ({args.mode}). Ejecuta: orq run {task_id}")
    return 0


def _stack(args) -> int:
    p = prof.load_slug(args.project)
    if not p.stack.services:
        console.print(f"{p.slug} no declara pila de pruebas (bloque [stack] del perfil)")
        return 0
    if args.action == "up":
        names = stack.up(p, p.root_path, lambda m: console.print(m, markup=False))
        console.print(f"Pila arriba: {', '.join(names)}", markup=False)
    elif args.action == "down":
        stack.down(p, lambda m: console.print(m, markup=False))
    else:
        rows = stack.status(p)
        for r in rows:
            console.print(f"{r['service']} ({r['kind']}): {'arriba' if r['up'] else 'abajo'}", markup=False)
        return 0 if all(r["up"] for r in rows) else 1
    return 0


def _design(args) -> int:
    p = prof.load_slug(args.project)
    ref = design.load(p)
    if ref is None:
        if args.check:
            raise OrqError(f"{p.slug} no declara diseño de referencia")
        console.print(f"{p.slug} no declara diseño de referencia (bloque [design] del perfil)")
        return 0
    bare = [s for s in ref.screens.values() if not s.images]
    console.print(f"Diseño {ref.ref} ({ref.commit[:12]}) en {ref.root}\n"
                  f"Pantallas: {len(ref.screens)} · con imagen {len(ref.screens) - len(bare)} · sin imagen {len(bare)}")
    for s in ref.screens.values():
        console.print(f"  {s.id} {s.label}: {', '.join(s.images) or 'sin imagen de referencia'}", markup=False)
    for x in ref.problems:
        console.print(f"  ! {x}", markup=False)
    comps = design.components(p)
    for c in comps:
        if not c.commands.capture:
            console.print(f"  ! {c.name} no tiene comando `capture`: el preflight no puede pasar", markup=False)
    if not comps:
        console.print("  ! ningún componente del perfil tiene interfaz: usa design.components", markup=False)
    if not ref.images(p.design.preflight_screen):
        console.print("  ! configura design.preflight_screen con una pantalla conocida (con imagen en el pin)", markup=False)
    if args.check:
        out = paths.captures_dir(p.slug, "preflight")
        checked = capture_flow.preflight(p, ref, out=out)
        console.print(f"Captura de prueba verificada en {out} (base {checked})", markup=False)
    return 0


def _adr(args, db: Db) -> int:
    if not getattr(args, "project", None):
        return _adr_orchestrator(args)
    p = prof.load_slug(args.project)
    index = ProjectAdrs(p)
    if args.acmd == "list":
        t = Table("ADR", "Estado", "Repo", "Título")
        for a in index.list():
            t.add_row(f"{a.number:04d}", a.status, a.component, a.title)
        console.print(t)
        for line in index.describe():
            console.print(line)
    elif args.acmd == "new":
        loc = _adr_location(p, args.component)
        n = index.next_number(db, task_id=f"cli {getpass.getuser()}")
        a = AdrStore(loc.root / p.adr.dir, loc.component, f"{loc.rel}/").create(
            args.title, args.context, args.decision, args.consequences, args.status, supersedes=args.supersedes, number=n)
        console.print(f"ADR {a.number:04d} creado: {a.path}\nEstá sin commit: revísalo y confírmalo en {loc.name}.")
    elif args.acmd == "status":
        a = next((x for x in index.list(from_worktree=True) if x.number == args.number), None)
        if a is None:
            raise OrqError(f"no existe el ADR {args.number:04d} en los repos de {p.slug}")
        a.path.write_text(adr_mod.set_status_text(a.path.read_text(encoding="utf-8"), args.status), encoding="utf-8")
        console.print(f"ADR {a.number:04d} → {args.status} ({a.path}; sin commit)")
    elif args.acmd == "migrate":
        _adr_migrate(p, index, args)
    return 0


def _adr_orchestrator(args) -> int:
    store = AdrStore.orchestrator()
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
    elif args.acmd == "migrate":
        raise OrqError("`adr migrate` necesita --project")
    return 0


def _adr_location(p: prof.ProjectProfile, component: str | None):
    if not component:
        return adr_mod.primary_location(p)
    loc = next((l for l in adr_mod.locations(p) if l.name == component), None)
    if loc is None:
        raise OrqError(f"{component!r} no es un componente con repo propio de {p.slug}")
    return loc


def _adr_migrate(p: prof.ProjectProfile, index: ProjectAdrs, args) -> None:
    """Copia los ADR del almacén viejo al repo. No renumera: si un número ya existe en el repo, lo deja y avisa."""
    source = args.source or paths.legacy_project_adr_dir(p.slug)
    legacy = AdrStore(source).list()
    if not legacy:
        console.print(f"Nada que migrar en {source}")
        return
    loc = _adr_location(p, args.component)
    dest = loc.root / p.adr.dir
    dest.mkdir(parents=True, exist_ok=True)
    existing = {a.number: a for a in index.list(from_worktree=True)}
    copied, kept, differ = [], [], []
    for a in legacy:
        if a.number in existing:
            have = existing[a.number]
            (kept if have.status == a.status else differ).append((a, have))
            continue
        text = a.path.read_text(encoding="utf-8")
        if not adr_mod.STATUS_LINE.search(text):
            text = text.replace("\n", f"\n- Estado: {a.status}\n", 1)
        (dest / a.path.name).write_text(text, encoding="utf-8")
        copied.append(a)
    console.print(f"Copiados a {dest}: {len(copied)}" + (" → " + ", ".join(f"{a.number:04d}" for a in copied) if copied else ""))
    if kept:
        console.print(f"Ya estaban en el repo con el mismo estado: {', '.join(f'{a.number:04d}' for a, _ in kept)}")
    for a, have in differ:
        console.print(f"[yellow]{a.number:04d}[/] está en {have.component} como {have.status} y en el almacén viejo como "
                      f"{a.status}: decide a mano (orq adr status {a.number} {a.status} --project {p.slug})")
    console.print(f"Sin commit: revisa {dest}, confírmalo y súbelo. Después renombra {source} para no volver a leerlo.")


if __name__ == "__main__":
    raise SystemExit(main())

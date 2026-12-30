"""Grafo de una tarea en LangGraph, persistido en SQLite (un hilo por tarea: thread_id = id de la tarea).

  verify     : prepare -> plan -> triage -> finalize                      (solo analiza y propone; nada se escribe)
  supervised : prepare -> explore -> plan -> ux -> triage -> gate_plan(persona) -> preflight -> isolate -> write_adr
               -> implement -> tester -> e2e -> devops -> checks -> capture -> review -> security -> visual
               -> gate_close(persona) -> finalize. Reintentos agotados o violación de permisos -> human (persona).
  full       : igual que supervised, pero los gates se aprueban solos. Preguntas, ADR y trabajo fuera de alcance van al
               backlog sin detenerse; reintentos agotados -> defer (backlog, la tarea queda `deferred`).
               `orq run` la reabre en el mismo worktree. Solo se detiene
               en casos CRÍTICOS (plan de riesgo alto, rutas protegidas/secretas, violación de permisos).

Antes de dejar una nota abierta, el PO consulta la solicitud y la fuente de verdad (índice Lucene y, si el trozo
no alcanza, el documento declarado). Si ya la responden, o no tienen respaldo en lo declarado, la nota se cierra. Un crítico, un aplazamiento o un fallo queda abierto. El PO
no decide si la tarea sigue. Un seguimiento de `full` solo se vuelve tarea si trae archivos, no está ya hecho
ni duplicado, y el PO lo deja vigente. Al terminar, la derivada avisa su estado (`orq signals`).

En el GATE-PLAN la persona (o el chat, con su ok) puede además pedir otro plan con observaciones (`revise`) o
reemplazarlo por uno editado (`edit`): ambos vuelven a `plan -> triage -> gate_plan` con un hash nuevo, hasta
`gates.max_plan_revisions` vueltas. Un plan dado desde el chat (`task new --plan-file`) entra por el mismo nodo `plan`
sin llamar al planificador y pasa por las mismas verificaciones críticas.

Los gates usan `interrupt()`: el proceso termina y la tarea se reanuda con `orq gate approve|reject`, incluso en otra
sesión, porque el estado vive en el checkpointer SQLite. Una aprobación vale solo para el hash que se mostró. Al reanudar,
LangGraph re-ejecuta el nodo del gate desde el principio: por eso los nodos con `interrupt()` no tienen efectos
secundarios y el backlog/ADR se escriben en nodos previos (triage, escalate).
"""
from __future__ import annotations

import hashlib
import json
import re
import sqlite3
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, TypedDict

from langgraph.checkpoint.sqlite import SqliteSaver
from langgraph.graph import END, START, StateGraph
from langgraph.types import Command, interrupt

from . import capture_flow, classification, code_graph, design, lessons, lucene_index, paths, po, prompts, screen_contract, stack
from . import trace as tr
from . import workspace as ws
from .adr import AdrStore, ProjectAdrs, clean_title, primary_location
from .db import TERMINAL, Db
from .errors import AgentTimeout, OrqError
from .jira import JiraClient
from .owners import WRITERS, is_e2e, is_test, needs_ux, owner_of, split
from .permissions import check_changes, grant_for, matches, with_dirs
from .profile import CHECK_KINDS, Jira, ProjectProfile
from .runner import AgentCall, Runner

_DELETE_WORDS = {"borrar", "borra", "eliminar", "elimina", "quitar", "quita"}
_CONDITIONAL = ("cuando exista", "cuando haya", "cuando se tenga", "cuando esté", "cuando este",
                "una vez que exista", "aún no existe", "aun no existe", "todavía no existe", "todavia no existe")
_OPEN_STATUSES = ("pending", "running", "waiting_gate", "deferred", "done")


class TaskState(TypedDict, total=False):
    task_id: str
    mode: str
    title: str
    requirement: str
    jira_key: str | None
    workdir: str
    repos: list[dict]
    commits: list[dict]
    pushed: list[str]
    baseline: dict[str, str]
    dossier: dict
    ux: dict | None
    plan: dict
    plan_hash: str
    plan_by: str               # planner · chat (plan dado al crear la tarea) · quien lo editó en el gate
    given_plan: dict | None    # plan a usar sin llamar al planificador (desde el chat o editado en el gate)
    plan_feedback: str         # observaciones de `gate revise`: el planificador rehace el plan
    plan_rounds: int           # vueltas de revisión/edición del plan
    plan_action: str           # approve · reject · revise · edit (salida del gate del plan)
    critical: list[str]
    trace_gaps: list[str]      # ids del requerimiento que el plan no cubre bien (ADR 0019)
    evidence: str | None       # reporte de evidencia [V]/[S] al cerrar
    handoff: list[dict]        # relevo de la última vuelta: qué hizo, verificó y no pudo cada escritor (ADR 0021)
    feedback_hash: str         # huella del último fallo: si se repite igual, se deja de reintentar
    retry_roles: list[str] | None  # zonas que la siguiente vuelta debe reescribir; None = todas (ADR 0024)
    active_from: float         # active_s al reabrir o tras una decisión humana: el tope por tarea cuenta desde ahí (ADR 0028)
    changed: list[str]
    violations: list[str]
    zone_notes: list[str]      # archivos que un escritor cambió fuera de su zona pero dentro del perfil: aviso, no bloqueo
    checks: list[dict]
    checked_tree: str
    design_base: dict[str, str]
    reference_commit: str
    diagnosis: list[dict]
    review: dict
    security: dict
    visual: dict | None        # comparación con el diseño de referencia; None = no aplica (ADR 0040)
    capture_evidence: dict | None
    reviewed_files: dict[str, str]
    reviewed_capture_hash: str
    verified_traces: dict[str, dict]
    open_findings: list[dict]
    pending_evidence: list[str]
    pending_decisions: list[str]
    last_failure_stage: str
    reopen_probe: bool
    rerun: str
    diff_hash: str
    feedback: str
    retries: int
    status: str
    detail: str
    commit: str | None
    adr: str | None
    accept_adr: list[str]
    spawned: list[str]
    cost_usd: float


@dataclass
class Ctx:
    profile: ProjectProfile
    runner: Runner
    db: Db
    jira_factory: Callable[[Jira], Any] = JiraClient
    progress: Callable[[str, str], None] | None = None


def digest(obj: Any) -> str:
    return hashlib.sha256(json.dumps(obj, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def critical_reasons(plan: dict, profile: ProjectProfile) -> list[str]:
    """Lo único que detiene una tarea `full`."""
    perms = profile.permissions
    out = []
    if plan.get("risk") == "high":
        out.append("plan de riesgo alto")
    for f in plan.get("files", []):
        if matches(f, perms.secret_paths):
            out.append(f"el plan toca una ruta secreta: {f}")
        elif matches(f, perms.protected_paths):
            out.append(f"el plan toca una ruta protegida: {f}")
    return out


PLAN_DECISIONS = ("approve", "reject", "revise", "edit")


def _hash_ok(decision: dict, expected_hash: str) -> bool:
    h = str(decision.get("hash", ""))
    return len(h) >= 8 and expected_hash.startswith(h)


def _decision_ok(decision: Any, expected_hash: str) -> tuple[bool, str]:
    if not isinstance(decision, dict) or not decision.get("by"):
        return False, "decisión inválida"
    if decision.get("decision") != "approve":
        return False, decision.get("reason") or "rechazado"
    if not _hash_ok(decision, expected_hash):
        return False, "el hash no coincide con lo que se mostró (cambió el plan o el diff)"
    return True, "aprobado"


def _wd(state: TaskState) -> ws.Workdir:
    return ws.Workdir.from_state(state)


CONTINUE_WRITER = ("\n\n## Tu vuelta anterior se cortó por tiempo\nLo que alcanzaste a escribir sigue en los archivos. "
                   "Revísalo y continúa desde ahí; no empieces de cero. Termina primero lo que el plan exige y verifica "
                   "al final.")
CONTINUE_READER = ("\n\n## Tu vuelta anterior se cortó por tiempo\nSé más directo: ve a lo esencial y responde con el "
                   "JSON del esquema sin recorrer de más.")


def roles_for_failure(failed: list[dict], changed: list[str], plan: dict) -> list[str] | None:
    """Zonas que deben reescribir tras comandos fallidos. None = todas (no se sabe a quién atribuirlo).

    Un fallo del check de citas es de pruebas. En los demás, si la salida nombra archivos cambiados, se rehacen sus
    zonas más el implementador (una prueba que falla puede ser culpa del código, no de la prueba)."""
    roles: set[str] = set()
    for c in failed:
        if c.get("kind") == "trace":
            how = {t.get("how") for t in plan.get("traces", [])}
            roles |= {"tester"} if "test" in how else set()
            roles |= {"e2e"} if "e2e" in how else set()
            continue
        tail = c.get("tail", "")
        hit = {owner_of(f) for f in changed if f in tail or f.replace("/", "\\") in tail}
        if not hit:
            return None
        roles |= hit | {"implementer"}
    return sorted(roles) or None


def roles_for_findings(findings: list[dict], plan: dict) -> list[str] | None:
    """Zonas que deben reescribir tras una revisión no aprobada. None = todas."""
    hows = {str(t.get("id", "")).upper(): t.get("how") for t in plan.get("traces", [])}
    roles: set[str] = set()
    for f in findings:
        where = str(f.get("file", "")).strip()
        if not where:
            return None
        if where.upper() in hows:  # hallazgo sobre un id de spec, no sobre un archivo
            how = hows[where.upper()]
            roles |= {"implementer"} | ({how} if how in ("e2e",) else {"tester"} if how == "test" else set())
        else:
            roles.add(owner_of(where))
    return sorted(roles) or None


def failure_print(feedback: str) -> str:
    """Huella de un fallo sin lo que cambia entre corridas (números, tiempos, rutas temporales, hashes)."""
    text = re.sub(r"[0-9a-f]{7,}", "#", feedback.lower())
    text = re.sub(r"\d+(\.\d+)?", "#", text)
    return hashlib.sha256(" ".join(text.split()).encode()).hexdigest()


def build(ctx: Ctx, checkpointer) -> Any:
    p = ctx.profile
    db = ctx.db

    loaded: dict[str, design.Reference | None] = {}

    def _reference() -> design.Reference | None:
        if "ref" not in loaded:
            loaded["ref"] = design.load(p)
        return loaded["ref"]

    def _progress(task_id: str, message: str) -> None:
        db.event(task_id, "progress", message)
        if ctx.progress:
            ctx.progress(task_id, message)

    def call(state: TaskState, role: str, prompt: str, schema: dict) -> tuple[dict, float]:
        tid, limit = state["task_id"], p.models.timeout_for(role)
        writes = role in WRITERS
        lap = (f"vuelta {state.get('retries', 0) + 1}/{p.gates.max_retries + 1}, "
               if writes or role in ("reviewer", "security", "visual") else "")
        _progress(tid, f"{role} empieza ({lap}tope {limit}s)")
        prompt = lucene_index.attach(p, state.get("requirement", ""), prompt)
        if role == "explorer":
            prompt = code_graph.attach(p, state.get("requirement", ""), prompt)
        ref = _reference()
        block = prompts.design_block(role, p, ref, state.get("plan"))
        grant = grant_for(role, p)
        if block or role == "visual":
            prompt += block
            shots = (state.get("visual") or {}).get("out")
            grant = with_dirs(grant, [ref.root] + ([Path(shots)] if shots else []))
        system = prompts.system_prompt(role, p)
        for extra in range(p.models.timeout_retries + 1):
            started = time.monotonic()
            try:
                res = ctx.runner.run(AgentCall(role=role, prompt=prompt, system=system, cwd=Path(state["workdir"]),
                                               grant=grant, model=getattr(p.models, role), schema=schema,
                                               timeout_s=limit, task_id=tid))
                db.add_active(tid, time.monotonic() - started)
                break
            except AgentTimeout:
                db.add_active(tid, time.monotonic() - started)
                if extra >= p.models.timeout_retries:
                    raise
                db.event(tid, "timeout", f"{role} superó {limit}s; continúa ({extra + 1}/{p.models.timeout_retries})")
                _progress(tid, f"{role} se pasó de {limit}s: sigue sobre lo que ya hizo "
                               f"({extra + 1}/{p.models.timeout_retries})")
                if extra == 0:
                    prompt += CONTINUE_WRITER if writes else CONTINUE_READER
        db.event(tid, role, json.dumps(res.output, ensure_ascii=False)[:2000])
        stored = 0.0
        row = db.task(tid, required=False)
        if row is not None:
            stored = float(row["cost_usd"] or 0)
        cost = max(stored, float(state.get("cost_usd") or 0.0)) + res.cost_usd
        db.set_cost(state["task_id"], cost)
        _progress(state["task_id"], f"{role} terminó · ${cost:.4f}")
        return res.output, cost

    # ---------------------------------------------------------------- nodos
    def prepare(state: TaskState) -> dict:
        wd = ws.planning_dir(p)  # el planificador solo lee el proyecto original
        base: dict = {**wd.to_state(), "retries": 0, "feedback": "", "cost_usd": 0.0, "status": "running", "spawned": [],
                      "commits": [], "pushed": [], "reviewed_files": {}, "reviewed_capture_hash": "",
                      "verified_traces": {}, "open_findings": [], "pending_evidence": [], "pending_decisions": [],
                      "last_failure_stage": "", "reopen_probe": False}
        ref = _reference()
        if ref:
            _progress(state["task_id"], f"diseño {ref.ref} ({ref.commit[:8]}): {len(ref.screens)} pantallas")
            base["reference_commit"] = ref.commit
        return base

    def _capture_candidates(state: TaskState) -> list:
        files = state.get("plan", {}).get("files") or state.get("changed") or []
        return design.touched(p, files) or design.components(p)

    def _capture_configured(state: TaskState) -> bool:
        candidates = _capture_candidates(state)
        return bool(candidates) and any(bool(c.commands.capture) for c in candidates)

    def _unconfigured_capture_msg(state: TaskState) -> str:
        candidates = _capture_candidates(state)
        if len(candidates) == 1:
            return f"{candidates[0].name}: falta el comando `capture` en el perfil"
        return "falta un componente con comando `capture` configurado en el perfil"

    def preflight(state: TaskState) -> dict:
        """Solo aplica a tareas de pantalla con comando `capture` configurado (ADR 0041)."""
        if state["mode"] == "verify" or not _is_design(state):
            return {}
        try:
            ref = _reference()
            if not ref:
                return {}
            if not _capture_configured(state):
                return {"reference_commit": ref.commit}
            started = time.monotonic()
            try:
                base = capture_flow.preflight(p, ref)
            finally:
                db.add_active(state["task_id"], time.monotonic() - started)
            db.event(state["task_id"], "capture_preflight", json.dumps(base, ensure_ascii=False))
            return {"reference_commit": ref.commit, "design_base": base}
        except (OrqError, OSError) as exc:
            _pause(state, "preflight", str(exc))

    def isolate(state: TaskState) -> dict:
        wd = ws.isolate(p, state["task_id"], state["plan"].get("files", []), base_commits=state.get("design_base"))
        where = ", ".join(f"{r.rel}@{r.branch}" for r in wd.repos) or "in place"
        db.event(state["task_id"], "isolate", f"{wd.path} ({where})")
        _progress(state["task_id"], f"worktree {where}")
        return wd.to_state()

    def write_adr(state: TaskState) -> dict:
        """Escribe el ADR del plan DENTRO del worktree, antes de implementar (ADR 0036).

        Así entra al diff: lo ve el revisor, cuenta en `changed` y el GATE-CIERRE lo acepta (ADR 0031). Va al repo que
        toca la tarea; si toca varios, al componente principal del perfil. El número se reserva en orq.db."""
        pl, tid = state.get("plan", {}), state["task_id"]
        adr = pl.get("adr", {})
        if not (adr.get("needed") and adr.get("title")) or state.get("adr"):
            return {}
        wd = _wd(state)
        target = _adr_target(wd, pl.get("files", []))
        comp, rel_prefix = target
        upd: dict = {}
        if not wd.isolated:
            upd["baseline"] = state.get("baseline") or ws.snapshot(wd.path)  # in_place: el ADR no es cambio del agente
        number = ProjectAdrs(p).next_number(db, task_id=tid)
        store = AdrStore(wd.path / rel_prefix, comp, f"{rel_prefix}/")
        title = clean_title(adr["title"])
        rec = store.create(title, adr.get("context", ""), adr.get("decision", ""), adr.get("consequences", ""),
                           origin=f"tarea {tid} ({state['mode']})", number=number)
        db.event(tid, "adr", f"{rec.rel} ({rec.status})")
        _progress(tid, f"ADR {rec.number:04d} escrito en {rec.rel}")
        if state["mode"] == "full":
            po.admit(ctx, tid, "decision", f"Revisar ADR {rec.number:04d}: {title}", rec.rel)
        upd["adr"] = rec.rel
        return upd

    def _adr_target(wd: ws.Workdir, files: list[str]) -> tuple[str, str]:
        """(componente, `<comp>/docs/adr` relativo al worktree) donde va el ADR de esta tarea."""
        if not wd.isolated:  # in_place: se escribe en la carpeta del proyecto, como todo lo demás de la tarea
            return (".", p.adr.dir)
        if len(wd.repos) == 1:
            r = wd.repos[0]
            return (r.rel, p.adr.dir if r.rel == "." else f"{r.rel}/{p.adr.dir}")
        primary = primary_location(p).component
        touched = [r.rel for r in wd.repos]
        comp = primary if primary in touched else touched[0]
        return (comp, p.adr.dir if comp == "." else f"{comp}/{p.adr.dir}")

    def explore(state: TaskState) -> dict:
        """Lee el proyecto una vez. Un plan dado desde el chat no lo necesita, y un revise reutiliza el contexto."""
        if state.get("given_plan") or state.get("dossier"):
            return {}
        out, cost = call(state, "explorer", prompts.explorer_prompt(state["requirement"]), prompts.EXPLORE_SCHEMA)
        return {"dossier": out, "cost_usd": cost}

    def plan(state: TaskState) -> dict:
        """Planifica (Opus en opusplan), replanifica con las observaciones del gate o adopta un plan dado."""
        reset = {"given_plan": None, "plan_feedback": "", "plan_action": ""}
        req = state["requirement"]
        given = state.get("given_plan")
        if given:
            out = prompts.normalize_plan(given)
            by = state.get("plan_by") or "chat"
            db.event(state["task_id"], "plan", f"plan de {by}: " + json.dumps(out, ensure_ascii=False)[:1900])
            return {**reset, "plan": out, "plan_hash": digest(out), "plan_by": by,
                    "trace_gaps": _gaps(req, out)}
        fb = state.get("plan_feedback", "")
        dossier = state.get("dossier") or None
        abierto = _open_work(db, p.slug, state["task_id"])
        prompt = (prompts.planner_revision_prompt(req, state["mode"], state["plan"], fb, dossier, abierto) if fb
                  else prompts.planner_prompt(req, state["mode"], dossier, tr.ids_in(req, p), abierto))
        out, cost = call(state, "planner", prompt, prompts.PLAN_SCHEMA)
        gaps = _gaps(req, out)
        corrections = list(dict.fromkeys([*gaps, *_design_errors({**state, "plan": out})]))
        if corrections:  # una sola vuelta automática para completar el plan
            _progress(state["task_id"], f"el plan deja {len(corrections)} comprobación(es) pendientes; el planificador lo completa")
            out, cost = call({**state, "cost_usd": cost}, "planner",
                             prompts.planner_revision_prompt(req, state["mode"], out, prompts.gaps_feedback(corrections),
                                                             dossier, abierto),
                             prompts.PLAN_SCHEMA)
            gaps = _gaps(req, out)
        return {**reset, "plan": out, "plan_hash": digest(out), "plan_by": "planner", "cost_usd": cost,
                "trace_gaps": gaps}

    def _gaps(requirement: str, plan_: dict) -> list[str]:
        return tr.plan_gaps(requirement, plan_, p) + design.unlisted(requirement, plan_, p)

    def _design_errors(state: TaskState) -> list[str]:
        ref = _reference()
        if not ref:
            return ["el plan declara pantallas, pero el proyecto no tiene un diseño fijado"] if _is_design(state) else []
        pl = state["plan"]
        return list(dict.fromkeys([*design.warnings(pl, p, ref), *design.unlisted(state["requirement"], pl, p),
                                   *screen_contract.validate(pl, p, ref)]))

    def ux(state: TaskState) -> dict:
        """Valida la interfaz del plan. Sin interfaz en el proyecto, no se llama a nadie."""
        if not needs_ux(p):
            return {}
        out, cost = call(state, "ux", prompts.ux_prompt(state["requirement"], state["plan"]), prompts.UX_SCHEMA)
        return {"ux": out, "cost_usd": cost}

    def triage(state: TaskState) -> dict:
        """Solo en full: lo que necesita decisión va al backlog y la tarea sigue; lo crítico se registra y detiene."""
        if state["mode"] != "full":
            return {"critical": []}
        pl, tid = state["plan"], state["task_id"]
        crit = critical_reasons(pl, p)
        open_items = [r for r in db.backlog(p.slug) if r["task_id"] == tid]
        if state.get("plan_rounds"):  # plan nuevo tras revise/edit: lo crítico del plan anterior ya no aplica
            for r in open_items:
                if r["kind"] == "critical":
                    db.resolve_backlog(r["id"], f"plan reemplazado (vuelta {state['plan_rounds']}, {state.get('plan_by')})")
        for reason in crit:
            po.admit(ctx, tid, "critical", reason, json.dumps(pl, ensure_ascii=False))
        ux_note = state.get("ux") or {}
        if ux_note.get("verdict") == "changes_needed":
            title = "UX pide cambios: " + (ux_note.get("summary") or "revisar la interfaz")
            if not any(r["kind"] == "decision" and r["title"] == title for r in open_items):
                po.admit(ctx, tid, "decision", title)
        asked = {r["title"] for r in open_items if r["kind"] == "question"}
        for q in pl.get("questions", []):
            if q not in asked:
                po.admit(ctx, tid, "question", q, "Supuestos aplicados: " + "; ".join(pl.get("assumptions", [])))
        for gap in state.get("trace_gaps", []):
            title = f"{po.GAP}{gap}"
            if title not in asked:
                po.admit(ctx, tid, "question", title, "El plan sigue adelante sin cubrirlo (full).")
        for t in tr.out_of_scope(pl):
            title = f"{po.OUT_OF_SCOPE}{t['id']}"
            if title not in asked:
                po.admit(ctx, tid, "question", title, t.get("detail", ""))
        return {"critical": crit}

    def _unverifiable(state: TaskState) -> list[str]:
        """Lo que el plan pide comprobar en ejecución y el perfil no puede ejecutar: se sabe al planificar, no al cerrar."""
        pl, out = state.get("plan", {}), []
        if any(t.get("how") == "e2e" for t in pl.get("traces", [])) and not any(c.commands.e2e for c in p.components):
            out.append("el plan cubre ids con e2e y el perfil no tiene comando `e2e`: ninguna e2e se ejecutará y esos ids "
                       "quedarán sin verificar al cierre")
        if _is_design(state) and not _capture_configured(state):
            out.append(f"el plan toca pantallas y {_unconfigured_capture_msg(state)}: no habrá capturas ni comparación visual")
        return out

    def gate_plan(state: TaskState) -> dict:
        crit = state.get("critical", [])
        errors = _design_errors(state)
        unverifiable = _unverifiable(state)
        if unverifiable:
            db.event(state["task_id"], "plan_warning", "; ".join(unverifiable))
        if state["mode"] == "full" and not crit and not errors:
            return {"detail": "GATE-PLAN aprobado por el orquestador (full)"
                              + (f"; sin forma de verificar: {'; '.join(unverifiable)}" if unverifiable else "")}
        rounds = state.get("plan_rounds", 0)
        warns = critical_reasons(state["plan"], p) if not crit else []
        warns += [f"trazabilidad: {g}" for g in state.get("trace_gaps", [])]
        warns += [f"diseño: {w}" for w in errors]
        warns += [f"verificación: {w}" for w in unverifiable]
        ux_note = state.get("ux") or {}
        if ux_note.get("verdict") == "changes_needed":
            warns.append("UX pide cambios: " + (ux_note.get("summary") or ""))
        decision = interrupt({"gate": "PLAN", "hash": state["plan_hash"], "plan": state["plan"], "critical": crit,
                              "warnings": warns, "design_errors": errors, "ux": ux_note or None,
                              "plan_by": state.get("plan_by", "planner"), "round": rounds,
                              "revisions_left": max(p.gates.max_plan_revisions - rounds, 0)})
        kind = decision.get("decision") if isinstance(decision, dict) else None
        if kind in ("revise", "edit") and decision.get("by") and _hash_ok(decision, state["plan_hash"]):
            if rounds >= p.gates.max_plan_revisions:
                return {"status": "rejected", "plan_action": "reject",
                        "detail": f"GATE-PLAN: se agotaron las {p.gates.max_plan_revisions} revisiones del plan"}
            if kind == "revise":
                return {"plan_action": "revise", "plan_rounds": rounds + 1, "plan_feedback": decision["feedback"],
                        "detail": f"GATE-PLAN: {decision['by']} pidió rehacer el plan"}
            return {"plan_action": "edit", "plan_rounds": rounds + 1, "given_plan": decision["plan"],
                    "plan_by": f"editado por {decision['by']}", "detail": f"GATE-PLAN: plan editado por {decision['by']}"}
        ok, why = _decision_ok(decision, state["plan_hash"])
        if not ok:
            return {"status": "rejected", "plan_action": "reject", "detail": f"GATE-PLAN: {why}"}
        if errors:
            raise OrqError("corrige el contrato de diseño mediante `orq gate edit` o `orq gate revise`")
        return {"plan_action": "approve", "detail": f"GATE-PLAN aprobado por {decision['by']}"}

    def _groups(state: TaskState) -> dict[str, list[str]]:
        groups = split(state.get("plan", {}).get("files", []))
        if not any(groups.values()):
            groups = {role: [] for role in WRITERS}
        only = state.get("retry_roles")
        if only:  # vuelta de corrección: solo las zonas implicadas en el fallo (ADR 0024)
            groups = ({r: groups.get(r, []) for r in only} if _is_design(state)
                      else {r: fs for r, fs in groups.items() if r in only} or groups)
        return groups

    def _writer_runs(role: str, groups: dict[str, list[str]]) -> bool:
        if role not in groups:
            return False
        if role == "implementer":
            return bool(groups.get("implementer")) or not any(groups.get(r) for r in WRITERS if r != "implementer")
        return bool(groups.get(role))

    def _write(role: str):
        """Un nodo por escritor (ADR 0030). Si ese agente se corta, el reintento reanuda aquí y no repite a los anteriores.
        Cada escritor recibe el contexto del explorador y el relevo de los anteriores de la misma vuelta (ADR 0021)."""
        def node(state: TaskState) -> dict:
            wd = _wd(state)
            baseline = state.get("baseline") or ({} if wd.isolated else ws.snapshot(wd.path))
            groups = _groups(state)
            only = state.get("retry_roles")
            if role == "implementer":
                # Una vuelta nueva empieza aquí: borra las violaciones de la vuelta anterior y arma el relevo. Las zonas
                # que no se repiten conservan lo que hicieron en la vuelta anterior.
                violations: list[str] = []
                notes: list[str] = []
                mark = "(vuelta anterior) "
                handoff = [{**h, "summary": mark + h.get("summary", "").removeprefix(mark)}
                           for h in state.get("handoff") or [] if only and h["role"] not in groups]
                if only:
                    _progress(state["task_id"], "corrige solo: " + ", ".join(r for r in WRITERS if r in groups))
            else:
                violations = list(state.get("violations") or [])
                notes = list(state.get("zone_notes") or [])
                handoff = list(state.get("handoff") or [])
            cost = state.get("cost_usd", 0.0)
            if _writer_runs(role, groups):
                before = set(ws.changed_files(wd, baseline, p.workspace.ignore))
                state = {**state, "cost_usd": cost, "baseline": baseline}
                out, cost = call(state, role, prompts.writer_prompt(role, state["requirement"], state["plan"],
                                                                    groups.get(role, []), state.get("feedback", ""),
                                                                    handoff, state.get("dossier")), prompts.IMPL_SCHEMA)
                handoff = [h for h in handoff if h["role"] != role] + [{
                    "role": role, "summary": str(out.get("summary", ""))[:600],
                    "verified": [v for v in out.get("verified", []) if isinstance(v, dict)][:10],
                    "blocked": [str(b)[:300] for b in out.get("blocked", [])][:10]}]
                for f in ws.changed_files(wd, baseline, p.workspace.ignore):
                    if f not in before and owner_of(f) != role:
                        # La zona es orden interno: lo que protege es el perfil (secretos, rutas protegidas, write_paths),
                        # que `check_changes` aplica al final a todo el diff. Aquí solo se avisa.
                        notes.append(f"{f}: lo cambió {role} y esa ruta es de {owner_of(f)}")
            upd: dict = {"baseline": baseline, "violations": violations, "zone_notes": notes, "handoff": handoff, "cost_usd": cost}
            if role == WRITERS[-1]:
                removed = ws.remove_planned(wd, state.get("plan", {}).get("remove") or [])
                if removed:
                    _progress(state["task_id"], "quitó " + ", ".join(removed))
                blocked = [f"{h['role']}: {b}" for h in handoff for b in h["blocked"]]
                if blocked and state["mode"] == "full":
                    seen = {r["title"] for r in db.backlog(p.slug) if r["task_id"] == state["task_id"]}
                    for b in blocked:
                        if f"{po.BLOCKED}{b}"[:300] not in seen:
                            po.admit(ctx, state["task_id"], "question", f"{po.BLOCKED}{b}",
                                     "Un agente no pudo hacerlo en su zona; la tarea siguió.")
                changed = ws.changed_files(wd, baseline, p.workspace.ignore)
                upd["changed"] = changed
                mine = state.get("adr")
                upd["violations"] = violations + check_changes(p.permissions, [f for f in changed if f != mine]) \
                    + design.blocked_write(p, changed)
            return upd
        node.__name__ = "implement" if role == "implementer" else role
        return node

    def checks(state: TaskState) -> dict:
        wd = Path(state["workdir"])
        started = time.monotonic()
        try:
            return _checks(state, wd)
        finally:
            db.add_active(state["task_id"], time.monotonic() - started)

    _ENV_ERR = re.compile(
        r"\b(?:ENOSPC|EADDRINUSE|ECONNREFUSED|ERR_CONNECTION_REFUSED|is not recognized as an internal)\b", re.I
    )

    def _checks(state: TaskState, wd: Path) -> dict:
        changed, fingerprint = _tree(state) if _is_design(state) else (state.get("changed", []), "")
        if _is_design(state):
            mine = state.get("adr")
            violations = (check_changes(p.permissions, [f for f in changed if f != mine])
                          + design.blocked_write(p, changed))
            if violations:
                return {"changed": changed, "violations": violations, "visual": None}
        setup = ws.run_setup(p, wd)
        if setup:
            _progress(state["task_id"], "entorno listo: " + ", ".join(f"{s['component']} setup" for s in setup))
        _progress(state["task_id"], "corriendo " + ", ".join(CHECK_KINDS))
        with_e2e = [c for c in p.components if c.commands.e2e and (wd / c.path).is_dir()]
        scoped_out = [c.name for c in with_e2e
                      if ws.SPECS_MARK in c.commands.e2e and not ws.e2e_specs(c, wd, changed)]
        if scoped_out:
            _progress(state["task_id"], "e2e sin specs de esta tarea, no se ejecuta: " + ", ".join(scoped_out))
        needs_stack = bool(p.stack.services) and len(scoped_out) < len(with_e2e)
        if needs_stack:
            started = time.monotonic()
            _progress(state["task_id"], "levantando la pila de pruebas")
            try:
                stack.up(p, wd, lambda m: _progress(state["task_id"], f"pila: {m}"))
            except OrqError as exc:  # un fallo del entorno no es del código de la tarea: pausa reanudable (ADR 0043)
                _pause(state, "checks", f"la pila de pruebas no levantó: {exc}")
            finally:
                db.add_active(state["task_id"], time.monotonic() - started)
        try:
            results = ws.run_checks(p, wd, CHECK_KINDS, changed)
        finally:
            if needs_stack and p.stack.stop == "after_checks":
                stack.down(p)
        cited = tr.citation_check(p, state.get("plan", {}), wd, changed if _is_design(state) else state.get("changed", []))
        if cited:
            results.append(cited)
        failed = [c for c in results if not c["ok"] and not c.get("advisory")]
        environmental = [
            c for c in failed
            # -1 = la e2e no cupo en el tope: ningún escritor lo arregla, así que no gasta una vuelta (ADR 0045)
            if (c["kind"] == "e2e" and (c.get("code") in (-1, 126, 127) or _ENV_ERR.search(c.get("tail", ""))))
            or (_is_design(state) and c["kind"] not in ("test", "e2e")
                and (c.get("code") in (-1, 126, 127) or _ENV_ERR.search(c.get("tail", ""))))
        ]
        if environmental:
            _pause(state, "checks", "\n".join(f"{c['component']}/{c['kind']}: {c['tail']}" for c in environmental))
        advisory = [c for c in results if not c["ok"] and c.get("advisory")]
        _progress(state["task_id"], (f"comandos: {len(results) - len(failed) - len(advisory)} ok, {len(failed)} fallaron"
                                     + (f", {len(advisory)} consultivo(s) con avisos" if advisory else ""))
                  if results else "sin comandos de verificación")
        if _is_design(state) and _tree(state)[1] != fingerprint:
            _pause(state, "checks", "los comandos cambiaron el diff; devuelve los archivos a su estado revisable")
        return {"checks": results, "checked_tree": fingerprint, "diagnosis": [], "visual": None,
                **({"reopen_probe": False} if not failed else {}),
                **({"changed": changed, "violations": []} if _is_design(state) else {})}

    def _tree(state: TaskState) -> tuple[list[str], str]:
        wd = _wd(state)
        changed = sorted(set(ws.changed_files(wd, state.get("baseline"), p.workspace.ignore)))
        heads = {r.rel: ws.git(wd.path / r.rel, "rev-parse", "HEAD").strip() for r in wd.repos}
        # Git representa todos los cambios a un binario con el mismo texto; guarda la huella de su contenido.
        files = {}
        for name in changed:
            f = wd.path / name
            if f.is_symlink():
                files[name] = ("link", str(f.readlink()))
            elif f.is_file():
                with f.open("rb") as stream:
                    files[name] = ("file", f.stat().st_mode, hashlib.file_digest(stream, "sha256").hexdigest())
            else:
                files[name] = ("missing",)
        return changed, digest({"heads": heads, "files": files})

    def _is_design(state: TaskState) -> bool:
        pl = state.get("plan", {})
        return bool(pl.get("screens") or (p.design.source and (
            design.touched(p, pl.get("files", [])) or design.unlisted(state.get("requirement", ""), pl, p))))

    def _pause(state: TaskState, step: str, reason: str) -> None:
        db.event(state["task_id"], f"{step}_paused", reason)
        raise OrqError(f"{step}: {reason}. Reanuda con `orq run {state['task_id']}`.")

    def _stale(state: TaskState) -> bool:
        return _is_design(state) and _tree(state)[1] != state.get("checked_tree")

    def _next_retry(state: TaskState, feedback: str, what: str, roles: list[str] | None) -> dict:
        """Cuenta la vuelta. Se deja de reintentar si el fallo es el mismo que el de la vuelta anterior (reintentar es
        gastar) o si la tarea ya agotó su tiempo activo (`gates.max_task_minutes`)."""
        n = state.get("retries", 0) + 1
        fp = failure_print(feedback)
        stop = max(n, p.gates.max_retries + 1)
        if feedback.strip() and fp == state.get("feedback_hash"):
            _progress(state["task_id"], f"{what}: el mismo fallo se repitió; se deja de reintentar")
            return {"retries": stop, "feedback_hash": fp, "retry_roles": roles,
                    "detail": f"{what}: el mismo fallo se repitió dos vueltas seguidas (intento {n})"}
        budget = p.gates.max_task_minutes
        used = max(active_seconds(db, state["task_id"]) - float(state.get("active_from") or 0.0), 0.0) / 60
        if budget and used >= budget and n <= p.gates.max_retries:
            _progress(state["task_id"], f"{what}: la tarea ya usó {used:.0f} de {budget} min; se deja de reintentar")
            return {"retries": stop, "feedback_hash": fp, "retry_roles": roles,
                    "detail": f"{what}: se agotó el tiempo de la tarea ({used:.0f} de {budget} min, intento {n})"}
        return {"retries": n, "feedback_hash": fp, "retry_roles": roles, "detail": f"{what} (intento {n})"}

    def diagnose_checks(state: TaskState) -> dict:
        from . import test_diagnosis

        failed = [c for c in state["checks"] if not c["ok"] and not c.get("advisory") and c["kind"] in ("test", "e2e")]
        started = time.monotonic()
        try:
            results = test_diagnosis.diagnose_test_failures(
                p, Path(state["workdir"]), [{**c, "tail": c.get("diagnostic_log", c["tail"])} for c in failed])
        finally:
            db.add_active(state["task_id"], time.monotonic() - started)
        db.event(state["task_id"], "test_diagnosis", json.dumps(results, ensure_ascii=False))
        return {"diagnosis": results}

    def pause_checks(state: TaskState) -> dict:
        _pause(state, "diagnóstico de pruebas", json.dumps(state["diagnosis"], ensure_ascii=False))

    def retry_checks(state: TaskState) -> dict:
        failed = [c for c in state["checks"] if not c["ok"] and not c.get("advisory")]
        fb = "\n".join(f"- `{c['cmd']}` ({c['component']}) falló:\n{c['tail'][-1500:]}" for c in failed)
        roles = roles_for_failure(failed, state.get("changed", []), state.get("plan", {}))
        reproduced = [d for d in state.get("diagnosis") or [] if d.get("status") == "reproduced"]
        if reproduced:
            fb += "\nDiagnóstico aislado:\n" + json.dumps(reproduced, ensure_ascii=False)
            roles = sorted(set(roles or ()) | {"implementer"}
                           | {"e2e" if c["kind"] == "e2e" else "tester" for c in failed if c["kind"] in ("test", "e2e")})
        if state.get("reopen_probe"):
            note = reopen_note(state.get("detail") or "")
            fb = "\n\n".join(x for x in (fb, note) if x)
            return {"retries": 0, "feedback_hash": "", "retry_roles": roles, "reopen_probe": False,
                    "last_failure_stage": "checks", "feedback": fb, "detail": "comandos fallidos tras reapertura",
                    "diff_hash": digest({"checks": state["checks"], "n": 0})}
        upd = _next_retry(state, fb, "comandos fallidos", roles)
        return {**upd, "feedback": fb, "last_failure_stage": "checks", "reopen_probe": False,
                "diff_hash": digest({"checks": state["checks"], "n": upd["retries"]})}

    def _trace_files(tid: str, trace_entry: dict, note: str, cited: dict[str, list[str]],
                     diffs: dict[str, str], part_files: list[str]) -> list[str]:
        files: set[str] = {f for f in cited.get(tid, []) if f in diffs}
        text = f"{trace_entry.get('detail', '')} {note}"
        for f in diffs:
            if f in text or Path(f).name in text:
                files.add(f)
            elif re.search(rf"(?<![A-Z0-9]){re.escape(tid)}(?!\d)", diffs[f], re.I):
                files.add(f)
        if not files:
            scope = [f for f in part_files if f in diffs] or list(diffs)
            how = trace_entry.get("how", "code")
            if how == "code":
                files = {f for f in scope if not is_test(f) and not is_e2e(f)} or set(scope)
            elif how == "e2e":
                files = {f for f in scope if is_e2e(f) or not is_test(f)} or set(scope)
            else:
                files = {f for f in scope if is_test(f) or not is_e2e(f)} or set(scope)
        return sorted(files)

    def _e2e_summary(state: TaskState) -> str:
        e2e = [c for c in state.get("checks", []) if c.get("kind") == "e2e"]
        if e2e:
            parts = []
            for c in e2e:
                if c["ok"] and c.get("executed") and not c.get("skipped"):
                    parts.append(f"{c['component']} (`{c['cmd']}`): OK")
                else:
                    parts.append(f"{c['component']} (`{c['cmd']}`): sin pruebas ejecutadas o con pruebas saltadas (pendiente)")
            return "E2E ejecutado por el orquestador: " + "; ".join(parts)
        if _is_design(state) or any(t.get("how") == "e2e" for t in state.get("plan", {}).get("traces", [])):
            return "E2E: no configurado en el perfil. El orquestador lo marca como pendiente; no rechaces el código por falta de ejecución de E2E."
        return ""

    def review(state: TaskState) -> dict:
        """Sin tope de archivos: el diff se revisa en partes y en vueltas siguientes solo recibe lo cambiado y lo abierto."""
        diffs = ws.file_diffs(_wd(state), state.get("changed", []))
        current_hashes = {f: digest(d) for f, d in diffs.items()}
        prev_hashes = state.get("reviewed_files") or {}
        prev_verified = state.get("verified_traces") or {}
        prev_open = state.get("open_findings") or []
        cap = state.get("capture_evidence") or {}
        cap_hash = cap.get("hash", "")
        cap_key = f"{cap.get('status', '')}:{cap_hash}"
        changed_since = {f for f in set(current_hashes) | set(prev_hashes) if current_hashes.get(f) != prev_hashes.get(f)}

        # Conservar ids ya verificados solo si ninguno de sus archivos cambió desde la vuelta anterior.
        kept_verified = {
            tid: entry for tid, entry in prev_verified.items()
            if entry.get("files") and not (set(entry["files"]) & changed_since)
        }
        invalidated_files = {
            f for tid, entry in prev_verified.items() if tid not in kept_verified
            for f in entry.get("files", []) if f in diffs
        }
        open_files = {f.get("file", "") for f in prev_open if f.get("file") in diffs}
        delta_files = {f for f in diffs if prev_hashes.get(f) != current_hashes[f]}

        prev_review = state.get("review") or {}
        if prev_hashes and not changed_since and not prev_open and prev_review.get("ok"):
            return {
                "diff_hash": digest({"diff": diffs, "checks": state.get("checks", []), "capture": cap_hash}),
                "reviewed_capture_hash": cap_key,
            }

        incremental = bool(prev_hashes)
        if incremental:
            target_files = sorted(delta_files | open_files | invalidated_files)
            if not target_files:
                target_files = sorted(diffs)
                incremental = False
            review_diffs = {f: diffs[f] for f in target_files}
        else:
            review_diffs = diffs

        batches, clipped = ws.review_batches(review_diffs)
        ev_state = classification.evidence_summary(state.get("checks", []), cap, _is_design(state), state.get("plan", {}))
        e2e_summary = _e2e_summary(state)
        cost, approved, findings, summaries, verdicts, batch_lessons = state.get("cost_usd", 0.0), True, [], [], [], []
        trace_parts: list[tuple[list[dict], list[str]]] = []
        for i, b in enumerate(batches or [{"files": [], "text": ""}], 1):
            sub = {**state, "cost_usd": cost}
            out, cost = call(sub, "reviewer",
                             prompts.reviewer_prompt(state["requirement"], state["plan"], b["text"], state.get("checks", []),
                                                     part=(i, max(len(batches), 1)), part_files=b["files"],
                                                     all_files=state.get("changed", []), clipped=clipped,
                                                     handoff=state.get("handoff"),
                                                     capture_evidence=cap if _is_design(state) else None,
                                                     e2e_summary=e2e_summary,
                                                     open_findings=prev_open if incremental else None,
                                                     verified_traces=kept_verified if incremental else None,
                                                     incremental=incremental),
                             prompts.REVIEW_SCHEMA)
            approved = approved and bool(out.get("approved"))
            findings += [dict(f) for f in out.get("findings", []) if isinstance(f, dict)]
            summaries.append(out.get("summary", ""))
            v_list = out.get("traces", [])
            verdicts.append(v_list)
            trace_parts.append((v_list, b["files"]))
            batch_lessons += list(out.get("lessons") or [])

        new_merged = tr.merge_verdicts(verdicts)
        merged: dict[str, dict] = {
            tid: {"id": tid, "verdict": "verified", "note": entry.get("note", "")}
            for tid, entry in kept_verified.items()
        }
        merged.update(new_merged)

        # Actualizar mapa de archivos por id verificado (para invalidar solo si cambia alguno suyo).
        plan_traces = {str(t.get("id", "")).upper(): t for t in state.get("plan", {}).get("traces", []) if t.get("id")}
        verified_traces: dict[str, dict] = dict(kept_verified)
        for v_list, pfiles in trace_parts:
            for v in v_list or []:
                tid = str(v.get("id", "")).upper()
                if not tid:
                    continue
                if merged.get(tid, {}).get("verdict") == "verified":
                    verified_traces[tid] = {
                        "id": tid, "verdict": "verified", "note": merged[tid].get("note", ""),
                        "files": _trace_files(tid, plan_traces.get(tid, {}), merged[tid].get("note", ""),
                                              ev_state.get("cited", {}), diffs, pfiles),
                    }
                elif tid in verified_traces:
                    verified_traces.pop(tid, None)

        findings += tr.missing_findings(state.get("plan", {}), merged, evidence_state=ev_state)

        for f in findings:
            f["cause"] = classification.classify_finding(f, ev_state)

        serious = [f for f in findings if f.get("severity") in ("blocker", "major")]
        actionable = [f for f in serious if f["cause"] in ("code", "test")]
        ev_findings = [f for f in serious if f["cause"] == "evidence"]
        dec_findings = [f for f in serious if f["cause"] == "decision"]

        # Solo guardar lecciones cuando hay rechazo real de código o prueba (no por falta de evidencia).
        if actionable or (not approved and not ev_findings and not dec_findings):
            learned = lessons.add(p.slug, batch_lessons, origin=state["task_id"])
            if learned:
                _progress(state["task_id"], f"lección guardada: {learned[0][:80]}")

        pending_ev = list(state.get("pending_evidence") or [])
        for f in ev_findings:
            entry = f"{f.get('file', '')}: {f.get('message', '')}".strip(": ")
            if entry and entry not in pending_ev:
                pending_ev.append(entry)

        pending_dec = list(state.get("pending_decisions") or [])
        seen_backlog = {r["title"] for r in db.backlog(p.slug) if r["task_id"] == state["task_id"]}
        for f in dec_findings:
            entry = f"{f.get('file', '')}: {f.get('message', '')}".strip(": ")
            if entry and entry not in pending_dec:
                pending_dec.append(entry)
            title = f"Decisión pendiente ({f.get('file', '')}): {f.get('message', '')}"[:300]
            if title not in seen_backlog:
                po.admit(ctx, state["task_id"], "question", title, f.get("message", ""))
                seen_backlog.add(title)

        ok = (not actionable) and (approved or bool(ev_findings) or bool(dec_findings))
        fb = "" if ok else ("\n".join(f"- [{f['severity']}] {f['file']}: {f['message']}" for f in actionable)
                            or " ".join(summaries))
        review = {"approved": approved, "ok": ok, "summary": " | ".join(s for s in summaries if s), "findings": findings,
                  "parts": len(batches), "files": len(review_diffs), "clipped": clipped, "traces": merged}
        return {
            "review": review,
            "diff_hash": digest({"diff": diffs, "checks": state.get("checks", []), "capture": cap_hash}),
            "reviewed_files": current_hashes,
            "reviewed_capture_hash": cap_key,
            "verified_traces": verified_traces,
            "open_findings": actionable,
            "pending_evidence": pending_ev,
            "pending_decisions": pending_dec,
            "feedback": fb,
            "cost_usd": cost,
        }

    def retry_review(state: TaskState) -> dict:
        serious = state.get("open_findings") or [
            f for f in state.get("review", {}).get("findings", [])
            if f.get("severity") in ("blocker", "major") and f.get("cause", "code") in ("code", "test")
        ]
        roles = roles_for_findings(serious, state.get("plan", {})) if serious else None
        return {**_next_retry(state, state.get("feedback", ""), "revisión no aprobada", roles),
                "last_failure_stage": "review"}

    def security(state: TaskState) -> dict:
        """Revisa el diff por riesgos de construcción. Mismo esquema y mismas partes que el revisor."""
        diffs = ws.file_diffs(_wd(state), state.get("changed", []))
        batches, clipped = ws.review_batches(diffs)
        cost, approved, findings, summaries = state.get("cost_usd", 0.0), True, [], []
        for i, b in enumerate(batches or [{"files": [], "text": ""}], 1):
            sub = {**state, "cost_usd": cost}
            out, cost = call(sub, "security",
                             prompts.security_prompt(state["requirement"], state["plan"], b["text"], state.get("checks", []),
                                                     part=(i, max(len(batches), 1)), part_files=b["files"],
                                                     all_files=state.get("changed", []), clipped=clipped),
                             prompts.REVIEW_SCHEMA)
            approved = approved and bool(out.get("approved"))
            findings += out.get("findings", [])
            summaries.append(out.get("summary", ""))
        serious = [f for f in findings if f.get("severity") in ("blocker", "major")]
        ok = approved and not serious
        fb = "" if ok else ("\n".join(f"- [{f['severity']}] {f['file']}: {f['message']}" for f in serious)
                            or " ".join(summaries))
        verdict = {"approved": approved, "ok": ok, "summary": " | ".join(s for s in summaries if s), "findings": findings,
                   "parts": len(batches), "files": len(diffs), "clipped": clipped}
        return {"security": verdict, "feedback": fb, "cost_usd": cost}

    def retry_security(state: TaskState) -> dict:
        """Igual que la revisión: rehace solo las zonas señaladas y corta si el mismo fallo se repite (ADR 0039)."""
        serious = [f for f in state.get("security", {}).get("findings", []) if f.get("severity") in ("blocker", "major")]
        roles = roles_for_findings(serious, state.get("plan", {})) if serious else None
        return {**_next_retry(state, state.get("feedback", ""), "seguridad no aprobada", roles),
                "last_failure_stage": "security"}

    def _shot_hash(built: dict[str, list[str]]) -> str:
        hashes = {}
        for shots in built.values():
            for name in shots:
                with Path(name).open("rb") as stream:
                    hashes[name] = hashlib.file_digest(stream, "sha256").hexdigest()
        return digest(hashes)

    def _fresh_evidence(state: TaskState) -> bool:
        cap = state.get("capture_evidence") or {}
        if cap.get("status") == "unconfigured":
            return True
        try:
            return bool(cap.get("built")) and cap["hash"] == _shot_hash(cap["built"])
        except OSError:
            return False

    def capture(state: TaskState) -> dict:
        if not _is_design(state):
            return {"capture_evidence": None, "rerun": ""}
        if _stale(state):
            return {"capture_evidence": None, "rerun": "checks"}
        ref = _reference()
        if not ref or (state.get("reference_commit") and ref.commit != state["reference_commit"]):
            _pause(state, "capture", "el diseño de referencia no coincide con el pin validado")
        errors = _design_errors(state)
        if errors:
            _pause(state, "capture", "el plan no tiene un contrato verificable: " + "; ".join(errors))
        if not _capture_configured(state):
            return {
                "capture_evidence": {"status": "unconfigured", "built": {}, "out": "", "hash": "",
                                     "pending": [_unconfigured_capture_msg(state)]},
                "rerun": "",
            }
        started = time.monotonic()
        try:
            out = paths.captures_dir(p.slug, state["task_id"])
            _progress(state["task_id"], f"captura de diseño en {out}")
            built = capture_flow.capture_task(p, Path(state["workdir"]), state["plan"], state.get("changed", []), out)
            if _stale(state):
                raise OrqError("el comando cambió archivos del diff revisado")
            return {"capture_evidence": {"status": "ok", "built": built, "out": str(out), "hash": _shot_hash(built),
                                         "pending": []}, "rerun": ""}
        except (OrqError, OSError) as exc:
            _pause(state, "capture", str(exc))
        finally:
            db.add_active(state["task_id"], time.monotonic() - started)

    def visual(state: TaskState) -> dict:
        if not _is_design(state):
            return {"visual": None, "rerun": ""}
        if _stale(state):
            return {"visual": None, "rerun": "checks"}
        if not _fresh_evidence(state):
            return {"visual": None, "rerun": "capture"}
        ref, pl = _reference(), state["plan"]
        if not ref or (state.get("reference_commit") and ref.commit != state["reference_commit"]):
            _pause(state, "visual", "el diseño de referencia no coincide con el pin validado")
        cap = state["capture_evidence"]
        if cap.get("status") == "unconfigured":
            result = {"ref": ref.ref, "commit": ref.commit, "findings": [], "by_spec": [], "compared": [],
                      "pending": list(cap.get("pending") or ["falta el comando `capture` en el perfil"]),
                      "out": "", "confirmed": [], "summary": "sin comando capture configurado", "ok": False}
            return {"visual": result, "feedback": "", "rerun": "",
                    "diff_hash": digest({"review": state["diff_hash"], "evidence": "unconfigured", "verdict": result})}
        built = cap["built"]
        result: dict = {"ref": ref.ref, "commit": ref.commit, "findings": [], "by_spec": [], "compared": [],
                        "pending": [], "out": cap["out"], "confirmed": []}
        cost, approved, summaries = state.get("cost_usd", 0.0), True, []
        for group in design.batches(list(built)):
            sub = {**state, "cost_usd": cost, "visual": result}
            res, cost = call(sub, "visual", prompts.visual_prompt(state["requirement"], pl, ref, {s: built[s] for s in group}),
                             prompts.VISUAL_SCHEMA)
            approved = approved and bool(res.get("approved"))
            findings = res.get("findings", [])
            result["findings"] += findings
            result["pending"] += res.get("pending", [])
            reviewed = set(res.get("reviewed", []))
            for s in group:
                result["pending"] += [f"{Path(shot).name}: comparación no acreditada"
                                      for shot in built[s] if Path(shot).name not in reviewed]
            result["confirmed"] += [
                f for f in findings if f.get("severity") in ("blocker", "major")
                and f.get("confirmed") is True and str(f.get("file", "")).upper() in group
                and any(Path(shot).name in reviewed for shot in built[str(f["file"]).upper()])
            ]
            result["by_spec"] += res.get("by_spec", [])
            for s in group:
                opened = [shot for shot in built[s] if Path(shot).name in reviewed]
                if opened:
                    result["compared"].append({"screen": s, "reference": ref.images(s), "built": opened})
            summaries.append(res.get("summary", ""))
        result["summary"] = " | ".join(s for s in summaries if s)
        result["ok"] = approved and not result["findings"] and not result["pending"]
        fb = "" if not result["confirmed"] else (
            "Diferencias graves confirmadas con el diseño de referencia:\n"
            + "\n".join(f"- [{f['severity']}] {f['file']}: {f['message']}" for f in result["confirmed"])
            + "".join(f"\n- capturas de {s}: {', '.join(shots)}" for s, shots in built.items()))
        return {"visual": result, "feedback": fb, "cost_usd": cost, "rerun": "",
                "diff_hash": digest({"review": state["diff_hash"], "evidence": cap["hash"], "verdict": result})}

    def retry_visual(state: TaskState) -> dict:
        return _next_retry(state, state["feedback"], "el diseño no coincide", ["implementer"])

    def _visual_open(state: TaskState) -> list[str]:
        """Lo que queda por resolver antes de una fusión automática."""
        v = state.get("visual") or {}
        outstanding = [f"{f['file']}: {f['message']}" for f in v.get("findings", [])] + list(v.get("pending", []))
        if v and not v.get("ok") and not outstanding:
            outstanding = [v.get("summary") or "el revisor visual no aprobó"]
        return outstanding

    def escalate(state: TaskState) -> dict:
        """full: una violación de permisos es crítica. Se registra (una sola vez) antes de esperar a la persona."""
        for v in state.get("violations", []):
            po.admit(ctx, state["task_id"], "critical", f"violación de permisos: {v}")
        return {"detail": "violación de permisos"}

    def human(state: TaskState) -> dict:
        h = state.get("diff_hash") or state["plan_hash"]
        decision = interrupt({"gate": "HUMAN", "hash": h, "reason": state.get("detail", ""),
                              "violations": state.get("violations", []), "feedback": state.get("feedback", "")})
        ok, why = _decision_ok(decision, h)
        if not ok:
            return {"status": "aborted", "detail": f"intervención humana: {why}"}
        viol = "\n".join(f"- Revierte o justifica: {v}" for v in state.get("violations", []))
        return {"retries": 0, "violations": [], "detail": "reintento aprobado", "feedback_hash": "", "retry_roles": None,
                "active_from": active_seconds(db, state["task_id"]),
                "feedback": "\n".join(x for x in (state.get("feedback", ""), viol, decision.get("feedback", "")) if x)}

    def defer(state: TaskState) -> dict:
        """full: no se pudo cerrar en los reintentos permitidos. No se detiene a nadie: queda en el backlog."""
        wd = _wd(state)
        where = f"rama(s) {', '.join(wd.branches)} en {wd.path}" if wd.isolated else "copia de trabajo"
        po.admit(ctx, state["task_id"], "deferred", f"No se cerró: {state['title']}",
                       f"{state.get('detail', '')}\nÚltimas observaciones:\n{state.get('feedback', '')}\nCambios en {where}.")
        why = (state.get("detail") or "").strip()
        detail = f"enviada al backlog tras {state.get('retries', 0)} intentos" + (f": {why}" if why else "")
        evidence = _evidence(state, "deferred")
        _jira_report(state, f"[orq] La tarea quedó en el backlog del orquestador: {detail}.")
        return {"status": "deferred", "detail": detail, "evidence": evidence}

    def _evidence(state: TaskState, status: str) -> str | None:
        """Reporte [V]/[S] de lo que de verdad quedó hecho. Un fallo al escribirlo no tumba la tarea."""
        task = {"id": state["task_id"], "title": state.get("title", ""), "project": p.slug, "mode": state["mode"],
                "status": status}
        try:
            path = tr.write_evidence(p, task, dict(state))
        except OSError as e:
            db.event(state["task_id"], "evidence", f"no se pudo escribir la evidencia: {e}")
            return None
        db.event(state["task_id"], "evidence", str(path))
        return str(path)

    def _jira_report(state: TaskState, text: str, transition: bool = False) -> None:
        """Comenta (y si se permite, mueve) el ticket. Un fallo de Jira nunca tumba la tarea: va al backlog."""
        key = state.get("jira_key")
        if not key or not p.jira.enabled or p.jira.write == "read":
            return
        try:
            client = ctx.jira_factory(p.jira)
            client.comment(key, text)
            if transition:
                client.transition(key)
            db.event(state["task_id"], "jira", f"{key}: comentado" + (" y movido" if transition else ""))
        except OrqError as e:
            po.admit(ctx, state["task_id"], "decision", f"No se pudo actualizar {key} en Jira", str(e))

    def _not_done(state: TaskState) -> list[str]:
        """Lo que impide decir «hecho = sí» (ADR 0019): huecos de trazabilidad, ids sin `verified`, lo bloqueado,
        evidencia o decisiones pendientes (ADR 0041) y el diseño con diferencias o sin comparar (ADR 0040)."""
        return ([f"trazabilidad: {g}" for g in state.get("trace_gaps", [])]
                + tr.unverified(state.get("plan", {}), state.get("review", {}).get("traces") or {})
                + [f"bloqueado ({h['role']}): {b}" for h in state.get("handoff") or [] for b in h.get("blocked", [])]
                + _e2e_open(state)
                + [f"evidencia: {x}" for x in state.get("pending_evidence") or []]
                + [f"decisión: {x}" for x in state.get("pending_decisions") or []]
                + [f"diseño: {v}" for v in _visual_open(state)])

    def _e2e_open(state: TaskState) -> list[str]:
        if not _is_design(state):
            return []
        e2e = [c for c in state.get("checks", []) if c.get("kind") == "e2e"]
        if not e2e:
            return ["E2E: no se ejecutó el comando del perfil"]
        return [f"E2E ({c['component']}): faltan pruebas ejecutadas o hay pruebas saltadas"
                for c in e2e if not c["ok"] or c.get("skipped") or not c.get("executed")]

    def _close_needs_person(state: TaskState) -> bool:
        """full fusiona solo si el plan es de riesgo bajo y la tarea está hecha de verdad (ADR 0034). El resto espera la
        aprobación del cierre. Sin `merge_on_close`, full cierra solo como antes: no toca la rama base."""
        if state["mode"] != "full":
            return True
        if not p.workspace.merge_on_close:
            return False
        return state.get("plan", {}).get("risk") != "low" or bool(_not_done(state))

    def _close_reason(state: TaskState) -> str:
        if state["mode"] != "full":
            return ""
        nd = _not_done(state)
        if nd:
            return ("La fusión automática espera a una persona: la tarea no está hecha de verdad (" + "; ".join(nd)[:1500]
                    + ").")
        return "La fusión automática espera a una persona: el plan no es de riesgo bajo."

    def _pending_close_adrs(state: TaskState) -> list[str]:
        if not state.get("workdir"):
            return []
        return ws.pending_adrs(_wd(state), state.get("changed", []), p.adr.dir)

    def gate_close(state: TaskState) -> dict:
        if _stale(state):
            return {"status": "running", "rerun": "checks", "detail": "cambió el diff; se repiten checks y revisiones"}
        if _is_design(state) and not _fresh_evidence(state):
            return {"status": "running", "rerun": "capture", "detail": "cambió la evidencia de captura"}
        if state["mode"] == "full" and not _close_needs_person(state):
            return {"detail": "GATE-CIERRE aprobado por el orquestador (full: comandos, revisión y seguridad en verde)",
                    "accept_adr": []}
        decision = interrupt({"gate": "CIERRE", "hash": state["diff_hash"], "changed": state.get("changed", []),
                              "push": _will_push(state["mode"]), "merge": _will_merge(state),
                              "adrs": _pending_close_adrs(state),
                              "checks": [{**{k: c[k] for k in ("component", "kind", "cmd", "ok")},
                                          "advisory": bool(c.get("advisory"))} for c in state.get("checks", [])],
                              "warnings": _advisory_warnings(state) + [f"trazabilidad: {g}" for g in state.get("trace_gaps", [])]
                              + [f"bloqueado ({h['role']}): {b}" for h in state.get("handoff", []) for b in h["blocked"]]
                              + _e2e_open(state)
                              + [f"evidencia: {x[:400]}" for x in state.get("pending_evidence") or []]
                              + [f"decisión: {x[:400]}" for x in state.get("pending_decisions") or []]
                              + [f"diseño: {v[:400]}" for v in _visual_open(state)],
                              "reason": _close_reason(state),
                              "review": state["review"], "security": state.get("security"),
                              "visual": state.get("visual")})
        ok, why = _decision_ok(decision, state["diff_hash"])
        if not ok:
            return {"status": "rejected", "detail": f"GATE-CIERRE: {why}"}
        wanted = decision.get("accept_adr") or []
        if isinstance(wanted, str):
            wanted = [wanted]
        pending = set(_pending_close_adrs(state))
        bad = [rel for rel in wanted if rel not in pending]
        if bad:
            raise OrqError("el cierre no puede aceptar un ADR que esta tarea no dejó pendiente: " + ", ".join(bad))
        return {"detail": f"GATE-CIERRE aprobado por {decision['by']}", "accept_adr": list(wanted)}

    def finalize(state: TaskState) -> dict:
        tid, mode, pl = state["task_id"], state["mode"], state.get("plan", {})
        row = db.task(tid)
        if row["status"] == "aborted":
            return {"status": "aborted", "detail": row["detail"], "rerun": ""}
        if mode != "verify" and _stale(state):
            return {"status": "running", "rerun": "checks", "detail": "cambió el diff antes de cerrar"}
        if mode != "verify" and _is_design(state) and not _fresh_evidence(state):
            return {"status": "running", "rerun": "capture", "detail": "cambió la evidencia de captura"}
        upd: dict = {"status": "done"}
        adr = pl.get("adr", {})
        if mode == "verify" and adr.get("needed") and adr.get("title"):
            # verify no escribe nada: la decisión propuesta queda en el backlog, con su texto, para decidirla
            po.admit(ctx, tid, "decision", f"ADR propuesto (verify): {clean_title(adr['title'])}",
                     f"## Contexto\n{adr.get('context', '')}\n\n## Decisión\n{adr.get('decision', '')}\n\n"
                     f"## Consecuencias\n{adr.get('consequences', '')}")
        upd["spawned"] = _followups(state, pl.get("followups", []))
        if mode == "verify":
            upd["detail"] = "propuesta lista (verify: no se modificó nada)"
            _jira_report(state, f"[orq] Propuesta (verify): {pl.get('summary', '')}\n" +
                         "\n".join(f"- {s}" for s in pl.get("steps", [])))
            return upd
        wd = _wd(state)
        clipped = state.get("review", {}).get("clipped", [])
        if clipped and mode == "full":
            po.admit(ctx, tid, "decision", f"Revisar a mano {len(clipped)} archivo(s) demasiado grandes",
                           "\n".join(clipped))
        if mode == "full":
            for c in state.get("checks", []):
                if c.get("advisory") and not c["ok"]:
                    po.admit(ctx, tid, "decision", f"{c['kind']} de {c['component']} con avisos: `{c['cmd']}`",
                             c.get("tail", "")[-3000:])
            todo = _visual_open(state)
            if todo:
                po.admit(ctx, tid, "decision", f"Diseño por revisar: {len(todo)} punto(s)", "\n".join(f"- {t}" for t in todo))
        upd["evidence"] = _evidence(state, "done")
        changed = list(state.get("changed") or [])
        accepted = ws.accept_adrs(wd, state.get("accept_adr") or [], changed, p.adr.dir) if wd.isolated else []
        if accepted:
            changed = list(dict.fromkeys([*changed, *accepted]))
            upd["changed"] = changed
        commits = (ws.commit(wd, f"{tid}: {state['title']}", changed)
                   if p.permissions.git != "none" and wd.isolated else [])
        upd["commits"] = commits
        merged = []
        if commits and _will_merge(state):
            merged = ws.merge_close(p, wd, tid, state["title"])
            upd["merged"] = merged
        if commits and _will_push(mode):
            upd["pushed"] = ws.push(wd, p.workspace.remote, commits)
            upd["detail"] = f"publicado en {p.workspace.remote}: {', '.join(upd['pushed'])}"
        elif merged:
            upd["detail"] = "fusionado en " + ", ".join(merged)
        elif wd.isolated:
            upd["detail"] = (f"cambio en la(s) rama(s) local(es) {', '.join(wd.branches)}" if commits
                             else "sin cambios que confirmar")
        else:
            upd["detail"] = "cambio aplicado en la copia de trabajo"
        review_txt = state.get("review", {}).get("summary", "")
        sec_txt = state.get("security", {}).get("summary", "")
        _jira_report(state, f"[orq] Tarea terminada ({mode}): {upd['detail']}.\n{review_txt}"
                     + (f"\nSeguridad: {sec_txt}" if sec_txt else ""),
                     transition=True)
        return upd

    def _advisory_warnings(state: TaskState) -> list[str]:
        return [f"zona: {n}" for n in state.get("zone_notes") or []] + [f"{c['kind']} de {c['component']} con avisos (consultivo): `{c['cmd']}`"
                for c in state.get("checks", []) if c.get("advisory") and not c["ok"]]

    def _will_push(mode: str) -> bool:
        return (p.permissions.git == "push_branch" and mode in p.permissions.push_modes and bool(p.workspace.remote)
                and p.workspace.isolation != "in_place")

    def _will_merge(state: TaskState) -> bool:
        return bool(p.workspace.merge_on_close) and p.workspace.isolation != "in_place" and state.get("mode") != "verify"

    def _followups(state: TaskState, followups: list[dict]) -> list[str]:
        spawned: list[str] = []
        changed = [_rel(f) for f in state.get("changed") or []]
        abierto = _open_work(db, p.slug, state["task_id"])
        siblings = [r for r in db.tasks(p.slug) if r["id"] != state["task_id"] and r["status"] != "aborted"]
        for f in followups:
            title, req = f.get("title", "").strip(), f.get("requirement", "").strip()
            files = [_rel(x) for x in f.get("files") or [] if isinstance(x, str) and x.strip()]
            if not title:
                continue
            auto = state["mode"] == "full" and not f.get("needs_decision") and "full" in p.permissions.modes \
                and len(spawned) < p.gates.max_auto_tasks
            if not auto:
                po.admit(ctx, state["task_id"], "followup", title, req)
                _progress(state["task_id"], f"backlog: {title}")
                continue
            why = _followup_block(title, req, files, changed, siblings)
            if why == "nota":
                po.admit(ctx, state["task_id"], "followup", title, req or title)
                _progress(state["task_id"], f"backlog: {title}")
                continue
            if why:
                _discard_followup(state["task_id"], title, why)
                continue
            try:
                verdict = po.review(ctx, state["task_id"], "followup", title, "", req,
                                    derived={"files": files, "changed": changed, "open_work": abierto})
            except OrqError as e:
                db.event(state["task_id"], "po", f"no disponible, el seguimiento se crea igual: {e}")
                verdict = None
            if verdict is not None and verdict.cost_usd:
                row = db.task(state["task_id"], required=False)
                if row is not None:
                    db.set_cost(state["task_id"], float(row["cost_usd"] or 0) + verdict.cost_usd)
            if verdict is not None and not verdict.open:
                _discard_followup(state["task_id"], title, f"PO ({verdict.verdict}): {verdict.reason or 'no sigue'}")
                continue
            child = db.new_task_id(title)
            db.create_task(child, p.slug, title,
                           derived_requirement(state["task_id"], state["title"], state.get("requirement", ""),
                                               req or title),
                           "full", parent=state["task_id"])
            spawned.append(child)
            siblings.append({"id": child, "title": title, "status": "pending", "plan": None})
            _progress(state["task_id"], f"DERIVADA {child} creada: {title}. Padre {state['task_id']}.")
        return spawned

    def _discard_followup(task_id: str, title: str, why: str) -> None:
        text = f"DERIVADA descartada ({why}): {title}. Padre {task_id}."
        db.event(task_id, "signal", text)
        _progress(task_id, text)

    # ---------------------------------------------------------------- rutas
    def after_triage(state: TaskState) -> str:
        return "finalize" if state["mode"] == "verify" else "gate_plan"

    def after_gate_plan(state: TaskState) -> str:
        if state.get("status") == "rejected":
            return END
        return "plan" if state.get("plan_action") in ("revise", "edit") else "preflight"

    def after_writers(state: TaskState) -> str:
        if state.get("violations"):
            return "escalate" if state["mode"] == "full" else "human"
        return "checks"

    def after_checks(state: TaskState) -> str:
        if state.get("violations"):
            return "escalate" if state["mode"] == "full" else "human"
        failed = [c for c in state.get("checks", []) if not c["ok"] and not c.get("advisory")]
        if not failed:
            return "capture"
        if _is_design(state) and any(c["kind"] in ("test", "e2e") for c in failed):
            return "diagnose_checks"
        return "retry_checks"

    def after_retry(state: TaskState) -> str:
        if state["retries"] <= p.gates.max_retries:
            return "implement"
        return "defer" if state["mode"] == "full" else "human"

    def after_review(state: TaskState) -> str:
        return "security" if state["review"]["ok"] else "retry_review"

    def after_security(state: TaskState) -> str:
        return "visual" if state["security"]["ok"] else "retry_security"

    def after_visual(state: TaskState) -> str:
        if state.get("rerun"):
            return state["rerun"]
        v = state.get("visual")
        return "retry_visual" if v and v.get("confirmed") else "gate_close"

    def after_retry_visual(state: TaskState) -> str:
        # Agotados los reintentos, la diferencia no tira la tarea: la decide una persona en el cierre (ADR 0040)
        return "implement" if state["retries"] <= p.gates.max_retries else "gate_close"

    def after_human(state: TaskState) -> str:
        return END if state.get("status") == "aborted" else "implement"

    def after_close(state: TaskState) -> str:
        if state.get("rerun"):
            return state["rerun"]
        return END if state.get("status") == "rejected" else "finalize"

    g = StateGraph(TaskState)
    for name, fn in (("prepare", prepare), ("explore", explore), ("plan", plan), ("ux", ux), ("triage", triage),
                     ("preflight", preflight), ("gate_plan", gate_plan),
                     ("isolate", isolate), ("write_adr", write_adr), ("implement", _write("implementer")), ("tester", _write("tester")),
                     ("e2e", _write("e2e")), ("devops", _write("devops")),
                     ("checks", checks), ("diagnose_checks", diagnose_checks), ("pause_checks", pause_checks),
                     ("retry_checks", retry_checks), ("review", review),
                     ("retry_review", retry_review), ("security", security), ("retry_security", retry_security),
                     ("capture", capture), ("visual", visual), ("retry_visual", retry_visual),
                     ("escalate", escalate), ("human", human), ("defer", defer),
                     ("gate_close", gate_close), ("finalize", finalize)):
        g.add_node(name, fn)
    g.add_edge(START, "prepare")
    g.add_edge("prepare", "explore")
    g.add_edge("explore", "plan")
    g.add_edge("plan", "ux")
    g.add_edge("ux", "triage")
    g.add_conditional_edges("triage", after_triage, ["finalize", "gate_plan"])
    g.add_conditional_edges("gate_plan", after_gate_plan, ["plan", "preflight", END])
    g.add_edge("preflight", "isolate")
    g.add_edge("isolate", "write_adr")
    g.add_edge("write_adr", "implement")
    g.add_edge("implement", "tester")
    g.add_edge("tester", "e2e")
    g.add_edge("e2e", "devops")
    g.add_conditional_edges("devops", after_writers, ["escalate", "human", "checks"])
    g.add_conditional_edges("checks", after_checks, ["capture", "diagnose_checks", "retry_checks", "escalate", "human"])
    g.add_conditional_edges("diagnose_checks",
                            lambda s: "pause_checks" if any(d.get("status") == "pause" for d in s.get("diagnosis") or [])
                            else "retry_checks",
                            ["retry_checks", "pause_checks"])
    g.add_edge("pause_checks", "checks")
    g.add_conditional_edges("retry_checks", after_retry, ["implement", "human", "defer"])
    g.add_conditional_edges("capture", lambda s: s.get("rerun") or "review", ["checks", "review"])
    g.add_conditional_edges("review", after_review, ["security", "retry_review"])
    g.add_conditional_edges("retry_review", after_retry, ["implement", "human", "defer"])
    g.add_conditional_edges("security", after_security, ["visual", "retry_security"])
    g.add_conditional_edges("retry_security", after_retry, ["implement", "human", "defer"])
    g.add_conditional_edges("visual", after_visual, ["gate_close", "retry_visual", "checks", "capture"])
    g.add_conditional_edges("retry_visual", after_retry_visual, ["implement", "gate_close"])
    g.add_edge("escalate", "human")
    g.add_conditional_edges("human", after_human, ["implement", END])
    g.add_edge("defer", END)
    g.add_conditional_edges("gate_close", after_close, ["finalize", "checks", "capture", END])
    g.add_conditional_edges("finalize", lambda s: s.get("rerun") or END, ["checks", "capture", END])
    return g.compile(checkpointer=checkpointer)


# ---------------------------------------------------------------- ejecución

class _Checkpointer:
    def __enter__(self) -> SqliteSaver:
        self.conn = sqlite3.connect(paths.checkpoints_db(), check_same_thread=False)
        return SqliteSaver(self.conn)

    def __exit__(self, *exc) -> None:
        self.conn.close()


def _sync(ctx: Ctx, graph, task_id: str) -> dict:
    snap = graph.get_state({"configurable": {"thread_id": task_id}})
    pending = [i.value for t in snap.tasks for i in t.interrupts]
    values = snap.values or {}
    row = ctx.db.task(task_id)
    if row["status"] == "aborted":
        return {"status": "aborted", "gate": None, "values": {**values, "detail": row["detail"]}}
    if pending:
        gate = pending[0]
        ctx.db.set_status(task_id, "waiting_gate", f"GATE-{gate['gate']} pendiente (hash {gate['hash'][:8]})", gate)
        _announce_child(ctx, task_id, "waiting_gate")
        return {"status": "waiting_gate", "gate": gate, "values": values}
    status = values.get("status", "running")
    if not snap.next and status == "running":
        status = "failed"
    if values.get("cost_usd") is not None:
        ctx.db.set_cost(task_id, values["cost_usd"])
    ctx.db.set_status(task_id, status, values.get("detail", ""))
    _announce_child(ctx, task_id, status)
    if status in ("done", "aborted"):
        note = _release_worktree(ctx, task_id, values)
        if note:
            detail = values.get("detail", "")
            detail = f"{detail} · {note}" if detail else note
            values = {**values, "detail": detail}
            ctx.db.set_status(task_id, status, detail)
    return {"status": status, "gate": None, "values": values}


def _failure_detail(e: Exception) -> str:
    """Any crash inside the graph leaves the task `failed` (retryable with `orq run`), never stuck in `running`."""
    return str(e) if isinstance(e, OrqError) else f"{type(e).__name__}: {e}"


def _release_worktree(ctx: Ctx, task_id: str, values: dict) -> str:
    """done y aborted ya no se reanudan. failed, deferred, rejected y waiting_gate conservan el checkout."""
    if not values.get("workdir") or not values.get("repos"):
        return ""
    wd = ws.Workdir.from_state(values)
    expected = paths.worktrees_dir(ctx.profile.slug) / task_id
    try:
        if Path(values["workdir"]).resolve() != expected.resolve():
            return ""
        if ws.retire(ctx.profile, task_id, wd, discard=values.get("status") == "done"):
            if ctx.progress:
                ctx.progress(task_id, "worktree retirado")
            return "worktree retirado"
        if expected.exists():
            return f"el worktree sigue en {expected}: tiene cambios sin commit"
    except OrqError as e:
        ctx.db.event(task_id, "retire", str(e))
        return f"el worktree sigue en {expected}: {e}"
    return ""


def _invoke(ctx: Ctx, task_id: str, payload: Any) -> dict:
    with _Checkpointer() as cp:
        graph = build(ctx, cp)
        try:
            graph.invoke(payload, {"configurable": {"thread_id": task_id}})
        except Exception as e:
            if ctx.db.task(task_id)["status"] != "aborted":
                ctx.db.set_status(task_id, "failed", _failure_detail(e))
            raise
        return _sync(ctx, graph, task_id)


def start(ctx: Ctx, task_id: str) -> dict:
    row = ctx.db.task(task_id)
    if row["status"] == "failed":
        return _retry_failed(ctx, task_id, row["detail"])
    if row["status"] == "deferred":
        return _resume_deferred(ctx, task_id)
    if row["status"] != "pending":
        raise OrqError(f"la tarea {task_id} está en {row['status']}: usa `orq gate` para reanudarla")
    if row["mode"] not in ctx.profile.permissions.modes:
        raise OrqError(f"el proyecto {ctx.profile.slug} no permite el modo {row['mode']}")
    ctx.db.set_status(task_id, "running")
    if row["parent"]:
        parent = ctx.db.task(row["parent"], required=False)
        padre = f"{row['parent']} ({parent['title']})" if parent else row["parent"]
        signal = f"DERIVADA {task_id} en curso: {row['title']}. Padre {padre}."
        ctx.db.event(task_id, "signal", signal)
        if ctx.progress:
            ctx.progress(task_id, signal)
    given = json.loads(row["plan"]) if row["plan"] else None
    return _invoke(ctx, task_id, {"task_id": task_id, "mode": row["mode"], "title": row["title"],
                                  "requirement": row["requirement"], "jira_key": row["jira_key"],
                                  "given_plan": given, "plan_by": "chat" if given else "planner", "plan_rounds": 0})


def continue_full(ctx: Ctx, task_id: str, decision: dict) -> dict:
    """full, cuando un gate detiene la tarea: el chat dice por qué, eso queda en el backlog y la tarea sigue.

    No vale en supervised: ahí la decisión es de una persona. El hash se comprueba antes de escribir el backlog."""
    row = ctx.db.task(task_id)
    if row["mode"] != "full":
        raise OrqError(f"`gate continue` solo existe en modo full (la tarea {task_id} es {row['mode']})")
    if row["status"] == "deferred":
        raise OrqError(f"la tarea {task_id} está deferred, no en un gate: `orq run {task_id}` la reabre en su worktree")
    if row["status"] != "waiting_gate":
        raise OrqError(f"la tarea {task_id} no espera ningún gate (estado {row['status']})")
    reason = str(decision.get("reason") or "").strip()
    if not reason:
        raise OrqError("continuar en full exige el motivo (--reason): es lo que queda en el backlog")
    gate = json.loads(row["pending_gate"] or "{}")
    if gate.get("gate") == "CIERRE":
        # El cierre de full espera porque la fusión automática no aplica (ADR 0031 y 0034): decide una persona.
        raise OrqError(f"el GATE-CIERRE de {task_id} no se continúa desde el chat: lo aprueba o rechaza una persona con "
                       f"`gate approve` o `gate reject`. Motivo: {gate.get('reason') or 'fusión a la rama base'}")
    if not _hash_ok(decision, gate.get("hash", "")):
        raise OrqError(f"el hash {decision.get('hash')!r} no es el del GATE-{gate.get('gate')} pendiente "
                       f"({gate.get('hash', '')[:8]})")
    evidence = {k: gate[k] for k in ("gate", "critical", "violations", "warnings", "reason", "feedback") if gate.get(k)}
    po.admit(ctx, task_id, "decision", reason, json.dumps(evidence, ensure_ascii=False))
    return resume(ctx, task_id, {"decision": "approve", "hash": decision["hash"], "by": decision.get("by") or "chat",
                                 "feedback": reason})


def _infer_failure_stage(values: dict) -> str:
    stage = str(values.get("last_failure_stage") or "").strip()
    if stage:
        return stage
    detail = (values.get("detail") or "").lower()
    if "comandos fallidos" in detail:
        return "checks"
    if "captura" in detail or "evidencia" in detail:
        return "capture"
    if "seguridad" in detail:
        return "security"
    return "review"


def _resume_deferred(ctx: Ctx, task_id: str) -> dict:
    """defer ya llegó a END. orq run retoma desde el paso que falló en el mismo worktree, con los reintentos en cero.

    - Si falló en `checks`: repite `checks` antes de llamar escritores (si era intermitente, pasa sin gastar vueltas).
    - Si faltaba evidencia/captura: va a `capture`.
    - Si fue `review`/`security`: vuelve solo a las zonas señaladas (`retry_roles`) conservando plan, relevo y hallazgos.
    """
    with _Checkpointer() as cp:
        graph = build(ctx, cp)
        config = {"configurable": {"thread_id": task_id}}
        snap = graph.get_state(config)
        values = snap.values or {}
        workdir = values.get("workdir")
        if not workdir or not Path(workdir).is_dir():
            where = f" ({workdir})" if workdir else ""
            raise OrqError(f"la tarea {task_id} quedó deferred y su worktree ya no está{where}")
        prev = (values.get("feedback") or "").strip()
        stage = _infer_failure_stage(values)
        base_update: dict = {
            "status": "running",
            "retries": 0,
            "feedback_hash": "",       # una reapertura es una decisión humana: la huella del fallo se reinicia
            "violations": [],
            "retry_roles": values.get("retry_roles"),
            "active_from": active_seconds(ctx.db, task_id),  # el tope por tarea cuenta desde la reapertura (ADR 0028)
            "feedback": "\n\n".join(x for x in (prev, reopen_note(values.get("detail") or "")) if x),
        }
        if stage == "checks":
            base_update["reopen_probe"] = True
            as_node = "devops"
        elif stage == "capture":
            base_update["reopen_probe"] = False
            as_node = "checks"
        else:
            base_update["reopen_probe"] = False
            as_node = "isolate"
        graph.update_state(config, base_update, as_node=as_node)
        po.admit(ctx, task_id, "decision", f"Reapertura de {task_id}",
                 "Se reabre la tarea deferred sobre el worktree que ya tenía.")
        ctx.db.set_status(task_id, "running", f"reapertura de deferred ({stage})")
        if ctx.progress:
            ctx.progress(task_id, f"reabre la tarea deferred en el worktree que ya tenía (retoma desde {stage})")
        try:
            graph.invoke(None, config)
        except Exception as e:
            ctx.db.set_status(task_id, "failed", _failure_detail(e))
            raise
        return _sync(ctx, graph, task_id)


def _retry_failed(ctx: Ctx, task_id: str, detail: str) -> dict:
    """Un fallo (por ejemplo el timeout de un agente) no crea otra tarea: se reanuda el mismo paso y el mismo worktree.

    El worktree y la rama `orq/<tarea>` se conservan, así que el agente ve lo que ya había escrito. El motivo del fallo
    queda en el backlog."""
    with _Checkpointer() as cp:
        graph = build(ctx, cp)
        snap = graph.get_state({"configurable": {"thread_id": task_id}})
        nxt = [str(n) for n in (snap.next or ())]
        if not nxt:
            raise OrqError(f"la tarea {task_id} falló ({detail}) y no quedó a mitad de un paso: hay que crear otra")
        if nxt == ["pause_checks"]:
            graph.update_state({"configurable": {"thread_id": task_id}},
                               {"detail": "se repiten los checks después del diagnóstico"}, as_node="pause_checks")
        elif not set(nxt) & {"preflight", "capture", "checks", "diagnose_checks"}:
            po.admit(ctx, task_id, "decision", f"Reintento tras fallo en {', '.join(nxt)}", detail)
        ctx.db.set_status(task_id, "running", f"reintento desde {', '.join(nxt)}")
        try:
            graph.invoke(None, {"configurable": {"thread_id": task_id}})
        except Exception as e:
            ctx.db.set_status(task_id, "failed", _failure_detail(e))
            raise
        return _sync(ctx, graph, task_id)


def resume(ctx: Ctx, task_id: str, decision: dict) -> dict:
    """Reanuda un gate. Una decisión mal formada o sobre un hash viejo se rechaza ANTES de tocar la tarea: el gate sigue
    pendiente y se puede volver a decidir."""
    row = ctx.db.task(task_id)
    if row["status"] == "deferred":
        raise OrqError(f"la tarea {task_id} está deferred, no en un gate: `orq run {task_id}` la reabre en su worktree")
    if row["status"] != "waiting_gate":
        raise OrqError(f"la tarea {task_id} no espera ningún gate (estado {row['status']})")
    gate = json.loads(row["pending_gate"] or "{}")
    kind = decision.get("decision")
    if kind not in PLAN_DECISIONS:
        raise OrqError(f"decisión desconocida: {kind}")
    if kind in ("revise", "edit") and gate.get("gate") != "PLAN":
        raise OrqError(f"`{kind}` solo aplica al GATE-PLAN (este es GATE-{gate.get('gate')})")
    if kind != "reject" and not _hash_ok(decision, gate.get("hash", "")):
        raise OrqError(f"el hash {decision.get('hash')!r} no es el del GATE-{gate.get('gate')} pendiente "
                       f"({gate.get('hash', '')[:8]}): revisa `orq gate show {task_id}`")
    if kind == "revise" and not str(decision.get("feedback", "")).strip():
        raise OrqError("`revise` necesita observaciones (--feedback)")
    if kind == "edit":
        decision = {**decision, "plan": prompts.normalize_plan(decision.get("plan"))}
    if kind == "approve" and gate.get("design_errors"):
        raise OrqError("corrige el contrato de diseño mediante `orq gate edit` o `orq gate revise`: "
                       + "; ".join(gate["design_errors"]))
    if kind == "approve" and gate.get("gate") == "CIERRE":
        wanted = decision.get("accept_adr") or []
        if isinstance(wanted, str):
            wanted = [wanted]
        pending = set(gate.get("adrs") or [])
        bad = [rel for rel in wanted if rel not in pending]
        if bad:
            raise OrqError("el cierre no puede aceptar un ADR que esta tarea no dejó pendiente: " + ", ".join(bad))
        decision = {**decision, "accept_adr": list(wanted)}
    ctx.db.event(task_id, "decision", json.dumps({k: v for k, v in decision.items() if k not in ("feedback", "plan")},
                                                 ensure_ascii=False)
                 + (f" · observaciones: {decision['feedback']}" if decision.get("feedback") else ""))
    return _invoke(ctx, task_id, Command(resume=decision))


def _rel(path: str) -> str:
    return path.replace("\\", "/").strip().lstrip("./")


def active_seconds(db: Db, task_id: str) -> float:
    row = db.task(task_id, required=False)
    return float(row["active_s"] or 0) if row else 0.0


def reopen_note(why: str) -> str:
    """Lo que recibe el implementador al reabrir una deferred. Si se atascó repitiendo el mismo fallo, se le pide otro
    enfoque: volver a intentar lo mismo es lo que la dejó deferred."""
    note = ("La tarea se reabrió después de quedar deferred. El trabajo del worktree se conserva. Corrige lo que falta."
            + (f"\nQuedó deferred por: {why.strip()}" if why.strip() else ""))
    if "mismo fallo" in why:
        note += ("\nLas vueltas anteriores repitieron el mismo fallo: no repitas ese enfoque. Lee el error completo, busca "
                 "la causa en el código que lo produce y cambia la estrategia; si la causa está fuera de tu zona, dilo en "
                 "`blocked`.")
    return note


def _open_work(db: Db, slug: str, task_id: str) -> str:
    rows = [r for r in db.tasks(slug) if r["id"] != task_id and r["status"] in _OPEN_STATUSES]
    return "\n".join(f"- [{r['status']}] {r['title']}" for r in rows[-40:])


def _stored_files(row) -> set[str]:
    if not row["plan"]:
        return set()
    try:
        data = json.loads(row["plan"])
    except json.JSONDecodeError:
        return set()
    return {_rel(f) for f in data.get("files", []) if isinstance(f, str) and f.strip()}


def _followup_block(title: str, requirement: str, files: list[str], changed: list[str], siblings) -> str | None:
    """None si puede nacer como tarea. 'nota' si va al backlog. Cualquier otro texto la descarta."""
    head = title.casefold().split(None, 1)[:1]
    if head and head[0] in _DELETE_WORDS:
        return "es un borrado: lo hace la tarea que tiene el archivo"
    text = f"{title}\n{requirement}".casefold()
    if not files or any(mark in text for mark in _CONDITIONAL):
        return "nota"
    if set(files) <= set(changed):
        return "ya quedó en el diff de esta tarea"
    folded = " ".join(title.casefold().split())
    for other in siblings:
        if " ".join(other["title"].casefold().split()) == folded:
            return f"ya existe como {other['id']} ({other['status']})"
        other_files = _stored_files(other)
        if other_files and set(files) <= other_files:
            return f"sus archivos ya están en {other['id']} ({other['status']})"
    return None


def _announce_child(ctx: Ctx, task_id: str, status: str) -> None:
    if status not in (*TERMINAL, "waiting_gate") or not ctx.progress:
        return
    row = ctx.db.task(task_id, required=False)
    if row and row["parent"]:
        ctx.progress(task_id, f"DERIVADA {task_id} {status}: {row['title']}. Padre {row['parent']}.")


def derived_requirement(parent_id: str, parent_title: str, parent_requirement: str, followup: str) -> str:
    """La derivada guarda su pedido y el requerimiento de la tarea que la originó, para no arrancar sin ese hilo."""
    parts = [p for p in (followup.strip(), f"Tarea padre {parent_id}: {parent_title}".strip(),
                         parent_requirement.strip()) if p]
    return "\n\n".join(parts)


def autopilot(ctx: Ctx, max_tasks: int | None = None, on_result=None) -> list[tuple[str, dict]]:
    """Ejecuta las tareas full pendientes, incluidas las derivadas que aparecen al terminar una.

    Cada derivada deja una señal (`DERIVADA … en curso`) antes de empezar, para que el chat sepa qué se está
    implementando sin esperar a que acabe la cadena."""
    limit = ctx.profile.gates.max_auto_tasks if max_tasks is None else max_tasks
    done: list[tuple[str, dict]] = []
    if ctx.profile.jira.enabled and ctx.profile.jira.auto_label:
        from .intake import pull_auto
        try:
            pull_auto(ctx.db, ctx.profile, ctx.jira_factory(ctx.profile.jira))
        except OrqError as e:
            po.admit(ctx, None, "critical", "no se pudieron leer los tickets de Jira", str(e))
    modes = {"full", ctx.profile.jira.auto_mode} if ctx.profile.jira.enabled else {"full"}
    while len(done) < max(limit, 1):
        rows = [r for r in ctx.db.pending(ctx.profile.slug) if r["mode"] in modes]
        if not rows:
            break
        tid = rows[0]["id"]
        try:
            res = start(ctx, tid)
        except OrqError as e:
            po.admit(ctx, tid, "critical", f"falló la ejecución: {e}")
            res = {"status": "failed", "gate": None, "values": {"detail": str(e)}}
        done.append((tid, res))
        if on_result:
            on_result(tid, res)
    return done


def mermaid() -> str:
    from .runner import FakeRunner
    dummy = ProjectProfile(name="x", slug="x", root=".", architecture="otro")
    return build(Ctx(dummy, FakeRunner(), None), None).get_graph().draw_mermaid()  # type: ignore[arg-type]

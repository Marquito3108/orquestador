"""Grafo de una tarea en LangGraph, persistido en SQLite (un hilo por tarea: thread_id = id de la tarea).

  verify     : prepare -> plan -> triage -> finalize                      (solo analiza y propone; nada se escribe)
  supervised : prepare -> plan -> triage -> gate_plan(persona) -> isolate -> write_adr -> implement -> tester -> e2e -> devops
               -> checks -> review -> security -> gate_close(persona)
               -> finalize. Reintentos agotados o violación de permisos -> human (persona).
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
import sqlite3
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, TypedDict

from langgraph.checkpoint.sqlite import SqliteSaver
from langgraph.graph import END, START, StateGraph
from langgraph.types import Command, interrupt

from . import code_graph, lucene_index, paths, po, prompts
from . import workspace as ws
from .adr import AdrStore, ProjectAdrs, clean_title, primary_location
from .db import TERMINAL, Db
from .errors import OrqError
from .jira import JiraClient
from .owners import WRITERS, needs_ux, owner_of, split
from .permissions import check_changes, grant_for, matches
from .profile import Jira, ProjectProfile, slugify
from .runner import AgentCall, Runner

CHECK_KINDS = ("build", "test", "lint")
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
    changed: list[str]
    violations: list[str]
    checks: list[dict]
    review: dict
    security: dict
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


def build(ctx: Ctx, checkpointer) -> Any:
    p = ctx.profile
    db = ctx.db

    def _progress(task_id: str, message: str) -> None:
        db.event(task_id, "progress", message)
        if ctx.progress:
            ctx.progress(task_id, message)

    def call(state: TaskState, role: str, prompt: str, schema: dict) -> tuple[dict, float]:
        _progress(state["task_id"], f"{role} empieza (tope {p.models.timeout_s}s)")
        prompt = lucene_index.attach(p, state.get("requirement", ""), prompt)
        if role == "explorer":
            prompt = code_graph.attach(p, state.get("requirement", ""), prompt)
        res = ctx.runner.run(AgentCall(role=role, prompt=prompt, system=prompts.system_prompt(role, p),
                                       cwd=Path(state["workdir"]), grant=grant_for(role, p), model=getattr(p.models, role),
                                       schema=schema, timeout_s=p.models.timeout_s, task_id=state["task_id"]))
        db.event(state["task_id"], role, json.dumps(res.output, ensure_ascii=False)[:2000])
        stored = 0.0
        row = db.task(state["task_id"], required=False)
        if row is not None:
            stored = float(row["cost_usd"] or 0)
        cost = max(stored, float(state.get("cost_usd") or 0.0)) + res.cost_usd
        db.set_cost(state["task_id"], cost)
        _progress(state["task_id"], f"{role} terminó · ${cost:.4f}")
        return res.output, cost

    # ---------------------------------------------------------------- nodos
    def prepare(state: TaskState) -> dict:
        wd = ws.planning_dir(p)  # el planificador solo lee el proyecto original
        return {**wd.to_state(), "retries": 0, "feedback": "", "cost_usd": 0.0, "status": "running", "spawned": [],
                "commits": [], "pushed": []}

    def isolate(state: TaskState) -> dict:
        wd = ws.isolate(p, state["task_id"], state["plan"].get("files", []))
        where = ", ".join(f"{r.rel}@{r.branch}" for r in wd.repos) or "in place"
        db.event(state["task_id"], "isolate", f"{wd.path} ({where})")
        _progress(state["task_id"], f"worktree {where}")
        return wd.to_state()

    def write_adr(state: TaskState) -> dict:
        """Escribe el ADR del plan DENTRO del worktree, antes de implementar (ADR 0026).

        Así entra al diff: lo ve el revisor, cuenta en `changed` y el GATE-CIERRE lo acepta (ADR 0024). Va al repo que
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
        given = state.get("given_plan")
        if given:
            out = prompts.normalize_plan(given)
            by = state.get("plan_by") or "chat"
            db.event(state["task_id"], "plan", f"plan de {by}: " + json.dumps(out, ensure_ascii=False)[:1900])
            return {**reset, "plan": out, "plan_hash": digest(out), "plan_by": by}
        fb = state.get("plan_feedback", "")
        dossier = state.get("dossier") or None
        abierto = _open_work(db, p.slug, state["task_id"])
        prompt = (prompts.planner_revision_prompt(state["requirement"], state["mode"], state["plan"], fb, dossier, abierto) if fb
                  else prompts.planner_prompt(state["requirement"], state["mode"], dossier, abierto))
        out, cost = call(state, "planner", prompt, prompts.PLAN_SCHEMA)
        return {**reset, "plan": out, "plan_hash": digest(out), "plan_by": "planner", "cost_usd": cost}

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
        return {"critical": crit}

    def gate_plan(state: TaskState) -> dict:
        crit = state.get("critical", [])
        if state["mode"] == "full" and not crit:
            return {"detail": "GATE-PLAN aprobado por el orquestador (full)"}
        rounds = state.get("plan_rounds", 0)
        warns = critical_reasons(state["plan"], p) if not crit else []
        ux_note = state.get("ux") or {}
        if ux_note.get("verdict") == "changes_needed":
            warns.append("UX pide cambios: " + (ux_note.get("summary") or ""))
        decision = interrupt({"gate": "PLAN", "hash": state["plan_hash"], "plan": state["plan"], "critical": crit,
                              "warnings": warns, "ux": ux_note or None,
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
        return {"plan_action": "approve", "detail": f"GATE-PLAN aprobado por {decision['by']}"}

    def _groups(state: TaskState) -> dict[str, list[str]]:
        groups = split(state.get("plan", {}).get("files", []))
        if not any(groups.values()):
            groups = {role: [] for role in WRITERS}
        return groups

    def _writer_runs(role: str, groups: dict[str, list[str]]) -> bool:
        if role == "implementer":
            return bool(groups.get("implementer")) or not any(groups.get(r) for r in WRITERS if r != "implementer")
        return bool(groups.get(role))

    def _write(role: str):
        """Un nodo por escritor. Si ese agente se corta, el reintento reanuda aquí y no repite a los anteriores."""
        def node(state: TaskState) -> dict:
            wd = _wd(state)
            baseline = state.get("baseline") or ({} if wd.isolated else ws.snapshot(wd.path))
            groups = _groups(state)
            # Una vuelta nueva empieza en el implementador y borra las violaciones de la vuelta anterior.
            violations = [] if role == "implementer" else list(state.get("violations") or [])
            cost = state.get("cost_usd", 0.0)
            if _writer_runs(role, groups):
                before = set(ws.changed_files(wd, baseline, p.workspace.ignore))
                state = {**state, "cost_usd": cost, "baseline": baseline}
                _, cost = call(state, role, prompts.writer_prompt(role, state["requirement"], state["plan"], groups[role],
                                                                  state.get("feedback", "")), prompts.IMPL_SCHEMA)
                for f in ws.changed_files(wd, baseline, p.workspace.ignore):
                    if f not in before and owner_of(f) != role:
                        violations.append(f"{f}: lo cambió {role} y esa ruta es de {owner_of(f)}")
            upd: dict = {"baseline": baseline, "violations": violations, "cost_usd": cost}
            if role == WRITERS[-1]:
                removed = ws.remove_planned(wd, state.get("plan", {}).get("remove") or [])
                if removed:
                    _progress(state["task_id"], "quitó " + ", ".join(removed))
                changed = ws.changed_files(wd, baseline, p.workspace.ignore)
                upd["changed"] = changed
                mine = state.get("adr")
                upd["violations"] = violations + check_changes(p.permissions, [f for f in changed if f != mine])
            return upd
        node.__name__ = "implement" if role == "implementer" else role
        return node

    def checks(state: TaskState) -> dict:
        _progress(state["task_id"], "corriendo build, test y lint")
        results = ws.run_checks(p, Path(state["workdir"]), CHECK_KINDS)
        failed = [c for c in results if not c["ok"]]
        _progress(state["task_id"], f"comandos: {len(results) - len(failed)} ok, {len(failed)} fallaron" if results
                  else "sin comandos de build, test o lint")
        return {"checks": results}

    def retry_checks(state: TaskState) -> dict:
        failed = [c for c in state["checks"] if not c["ok"]]
        n = state.get("retries", 0) + 1
        return {"feedback": "\n".join(f"- `{c['cmd']}` ({c['component']}) falló:\n{c['tail'][-1500:]}" for c in failed),
                "retries": n, "diff_hash": digest({"checks": state["checks"], "n": n}),
                "detail": f"comandos fallidos (intento {n})"}

    def review(state: TaskState) -> dict:
        """Sin tope de archivos: el diff se revisa en partes y se aprueba solo si TODAS las partes se aprueban."""
        diffs = ws.file_diffs(_wd(state), state.get("changed", []))
        batches, clipped = ws.review_batches(diffs)
        cost, approved, findings, summaries = state.get("cost_usd", 0.0), True, [], []
        for i, b in enumerate(batches or [{"files": [], "text": ""}], 1):
            sub = {**state, "cost_usd": cost}
            out, cost = call(sub, "reviewer",
                             prompts.reviewer_prompt(state["requirement"], state["plan"], b["text"], state.get("checks", []),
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
        review = {"approved": approved, "ok": ok, "summary": " | ".join(s for s in summaries if s), "findings": findings,
                  "parts": len(batches), "files": len(diffs), "clipped": clipped}
        return {"review": review, "diff_hash": digest({"diff": diffs, "checks": state.get("checks", [])}),
                "feedback": fb, "cost_usd": cost}

    def retry_review(state: TaskState) -> dict:
        n = state.get("retries", 0) + 1
        return {"retries": n, "detail": f"revisión no aprobada (intento {n})"}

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
        n = state.get("retries", 0) + 1
        return {"retries": n, "detail": f"seguridad no aprobada (intento {n})"}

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
        return {"retries": 0, "violations": [], "detail": "reintento aprobado",
                "feedback": "\n".join(x for x in (state.get("feedback", ""), viol, decision.get("feedback", "")) if x)}

    def defer(state: TaskState) -> dict:
        """full: no se pudo cerrar en los reintentos permitidos. No se detiene a nadie: queda en el backlog."""
        wd = _wd(state)
        where = f"rama(s) {', '.join(wd.branches)} en {wd.path}" if wd.isolated else "copia de trabajo"
        po.admit(ctx, state["task_id"], "deferred", f"No se cerró: {state['title']}",
                       f"{state.get('detail', '')}\nÚltimas observaciones:\n{state.get('feedback', '')}\nCambios en {where}.")
        detail = f"enviada al backlog tras {state.get('retries', 0)} intentos"
        _jira_report(state, f"[orq] La tarea quedó en el backlog del orquestador: {detail}.")
        return {"status": "deferred", "detail": detail}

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

    def _close_needs_person(state: TaskState) -> bool:
        """full fusiona solo si el plan es de riesgo bajo. El resto espera la aprobación del cierre."""
        if state["mode"] != "full":
            return True
        return bool(p.workspace.merge_on_close) and state.get("plan", {}).get("risk") != "low"

    def _pending_close_adrs(state: TaskState) -> list[str]:
        if not state.get("workdir"):
            return []
        return ws.pending_adrs(_wd(state), state.get("changed", []), p.adr.dir)

    def gate_close(state: TaskState) -> dict:
        if state["mode"] == "full" and not _close_needs_person(state):
            return {"detail": "GATE-CIERRE aprobado por el orquestador (full: comandos, revisión y seguridad en verde)",
                    "accept_adr": []}
        decision = interrupt({"gate": "CIERRE", "hash": state["diff_hash"], "changed": state.get("changed", []),
                              "push": _will_push(state["mode"]), "merge": _will_merge(state),
                              "adrs": _pending_close_adrs(state),
                              "checks": [{k: c[k] for k in ("component", "kind", "cmd", "ok")} for c in state.get("checks", [])],
                              "review": state["review"], "security": state.get("security")})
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
        for i, f in enumerate(followups):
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
            child = f"T-{datetime.now():%Y%m%d-%H%M%S}-{i}-{slugify(title)[:20]}"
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
        return "plan" if state.get("plan_action") in ("revise", "edit") else "isolate"

    def after_writers(state: TaskState) -> str:
        if state.get("violations"):
            return "escalate" if state["mode"] == "full" else "human"
        return "checks"

    def after_checks(state: TaskState) -> str:
        return "review" if all(c["ok"] for c in state.get("checks", [])) else "retry_checks"

    def after_retry(state: TaskState) -> str:
        if state["retries"] <= p.gates.max_retries:
            return "implement"
        return "defer" if state["mode"] == "full" else "human"

    def after_review(state: TaskState) -> str:
        return "security" if state["review"]["ok"] else "retry_review"

    def after_security(state: TaskState) -> str:
        return "gate_close" if state["security"]["ok"] else "retry_security"

    def after_human(state: TaskState) -> str:
        return END if state.get("status") == "aborted" else "implement"

    def after_close(state: TaskState) -> str:
        return END if state.get("status") == "rejected" else "finalize"

    g = StateGraph(TaskState)
    for name, fn in (("prepare", prepare), ("explore", explore), ("plan", plan), ("ux", ux), ("triage", triage),
                     ("gate_plan", gate_plan),
                     ("isolate", isolate), ("write_adr", write_adr), ("implement", _write("implementer")), ("tester", _write("tester")),
                     ("e2e", _write("e2e")), ("devops", _write("devops")),
                     ("checks", checks), ("retry_checks", retry_checks), ("review", review),
                     ("retry_review", retry_review), ("security", security), ("retry_security", retry_security),
                     ("escalate", escalate), ("human", human), ("defer", defer),
                     ("gate_close", gate_close), ("finalize", finalize)):
        g.add_node(name, fn)
    g.add_edge(START, "prepare")
    g.add_edge("prepare", "explore")
    g.add_edge("explore", "plan")
    g.add_edge("plan", "ux")
    g.add_edge("ux", "triage")
    g.add_conditional_edges("triage", after_triage, ["finalize", "gate_plan"])
    g.add_conditional_edges("gate_plan", after_gate_plan, ["plan", "isolate", END])
    g.add_edge("isolate", "write_adr")
    g.add_edge("write_adr", "implement")
    g.add_edge("implement", "tester")
    g.add_edge("tester", "e2e")
    g.add_edge("e2e", "devops")
    g.add_conditional_edges("devops", after_writers, ["escalate", "human", "checks"])
    g.add_conditional_edges("checks", after_checks, ["review", "retry_checks"])
    g.add_conditional_edges("retry_checks", after_retry, ["implement", "human", "defer"])
    g.add_conditional_edges("review", after_review, ["security", "retry_review"])
    g.add_conditional_edges("retry_review", after_retry, ["implement", "human", "defer"])
    g.add_conditional_edges("security", after_security, ["gate_close", "retry_security"])
    g.add_conditional_edges("retry_security", after_retry, ["implement", "human", "defer"])
    g.add_edge("escalate", "human")
    g.add_conditional_edges("human", after_human, ["implement", END])
    g.add_edge("defer", END)
    g.add_conditional_edges("gate_close", after_close, ["finalize", END])
    g.add_edge("finalize", END)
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


def _release_worktree(ctx: Ctx, task_id: str, values: dict) -> str:
    """done y aborted ya no se reanudan. failed, deferred, rejected y waiting_gate conservan el checkout."""
    if not values.get("workdir") or not values.get("repos"):
        return ""
    wd = ws.Workdir.from_state(values)
    expected = paths.worktrees_dir(ctx.profile.slug) / task_id
    try:
        if Path(values["workdir"]).resolve() != expected.resolve():
            return ""
        if ws.retire(ctx.profile, task_id, wd):
            if ctx.progress:
                ctx.progress(task_id, "worktree retirado")
            return "worktree retirado"
    except OrqError as e:
        ctx.db.event(task_id, "retire", str(e))
        return f"el worktree sigue en {expected}: {e}"
    return ""


def _invoke(ctx: Ctx, task_id: str, payload: Any) -> dict:
    with _Checkpointer() as cp:
        graph = build(ctx, cp)
        try:
            graph.invoke(payload, {"configurable": {"thread_id": task_id}})
        except OrqError as e:
            ctx.db.set_status(task_id, "failed", str(e))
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
    if not _hash_ok(decision, gate.get("hash", "")):
        raise OrqError(f"el hash {decision.get('hash')!r} no es el del GATE-{gate.get('gate')} pendiente "
                       f"({gate.get('hash', '')[:8]})")
    evidence = {k: gate[k] for k in ("gate", "critical", "violations", "warnings", "reason", "feedback") if gate.get(k)}
    po.admit(ctx, task_id, "decision", reason, json.dumps(evidence, ensure_ascii=False))
    return resume(ctx, task_id, {"decision": "approve", "hash": decision["hash"], "by": decision.get("by") or "chat",
                                 "feedback": reason})


def _resume_deferred(ctx: Ctx, task_id: str) -> dict:
    """defer ya llegó a END. orq run vuelve a implementar en el mismo worktree, con los reintentos en cero.

    No crea otra tarea ni otro worktree: el diff sin commitear sigue ahí. Si la carpeta ya no existe, se dice y no se toca el checkpoint."""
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
        note = ("La tarea se reabrió después de quedar deferred. El trabajo del worktree se conserva. "
                "Corrige lo que falta.")
        graph.update_state(config, {
            "status": "running",
            "retries": 0,
            "feedback": "\n\n".join(p for p in (prev, note) if p),
        }, as_node="isolate")
        po.admit(ctx, task_id, "decision", f"Reapertura de {task_id}",
                 "Se reabre la tarea deferred sobre el worktree que ya tenía.")
        ctx.db.set_status(task_id, "running", "reapertura de deferred")
        if ctx.progress:
            ctx.progress(task_id, "reabre la tarea deferred en el worktree que ya tenía")
        try:
            graph.invoke(None, config)
        except OrqError as e:
            ctx.db.set_status(task_id, "failed", str(e))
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
        po.admit(ctx, task_id, "decision", f"Reintento tras fallo en {', '.join(nxt)}", detail)
        ctx.db.set_status(task_id, "running", f"reintento desde {', '.join(nxt)}")
        try:
            graph.invoke(None, {"configurable": {"thread_id": task_id}})
        except OrqError as e:
            ctx.db.set_status(task_id, "failed", str(e))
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

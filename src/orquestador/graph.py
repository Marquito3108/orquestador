"""Grafo de una tarea en LangGraph, persistido en SQLite (un hilo por tarea: thread_id = id de la tarea).

  verify     : prepare -> plan -> triage -> finalize                      (solo analiza y propone; nada se escribe)
  supervised : prepare -> plan -> triage -> gate_plan(persona) -> implement -> checks -> review -> gate_close(persona)
               -> finalize. Reintentos agotados o violación de permisos -> human (persona).
  full       : igual que supervised, pero los gates se aprueban solos. Preguntas, ADR y trabajo fuera de alcance van al
               backlog sin detenerse; reintentos agotados -> defer (backlog, la tarea queda `deferred`). Solo se detiene
               en casos CRÍTICOS (plan de riesgo alto, rutas protegidas/secretas, violación de permisos).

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

from . import paths, prompts
from . import workspace as ws
from .adr import AdrStore
from .db import Db
from .errors import OrqError
from .jira import JiraClient
from .permissions import check_changes, grant_for, matches
from .profile import Jira, ProjectProfile, slugify
from .runner import AgentCall, Runner

CHECK_KINDS = ("build", "test", "lint")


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
    plan: dict
    plan_hash: str
    critical: list[str]
    changed: list[str]
    violations: list[str]
    checks: list[dict]
    review: dict
    diff_hash: str
    feedback: str
    retries: int
    status: str
    detail: str
    commit: str | None
    adr: str | None
    spawned: list[str]
    cost_usd: float


@dataclass
class Ctx:
    profile: ProjectProfile
    runner: Runner
    db: Db
    jira_factory: Callable[[Jira], Any] = JiraClient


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


def _decision_ok(decision: Any, expected_hash: str) -> tuple[bool, str]:
    if not isinstance(decision, dict) or not decision.get("by"):
        return False, "decisión inválida"
    if decision.get("decision") != "approve":
        return False, decision.get("reason") or "rechazado"
    h = str(decision.get("hash", ""))
    if len(h) < 8 or not expected_hash.startswith(h):
        return False, "el hash no coincide con lo que se mostró (cambió el plan o el diff)"
    return True, "aprobado"


def _wd(state: TaskState) -> ws.Workdir:
    return ws.Workdir.from_state(state)


def build(ctx: Ctx, checkpointer) -> Any:
    p = ctx.profile
    db = ctx.db

    def call(state: TaskState, role: str, prompt: str, schema: dict) -> tuple[dict, float]:
        res = ctx.runner.run(AgentCall(role=role, prompt=prompt, system=prompts.system_prompt(role, p),
                                       cwd=Path(state["workdir"]), grant=grant_for(role, p), model=getattr(p.models, role),
                                       schema=schema, timeout_s=p.models.timeout_s, task_id=state["task_id"]))
        db.event(state["task_id"], role, json.dumps(res.output, ensure_ascii=False)[:2000])
        return res.output, state.get("cost_usd", 0.0) + res.cost_usd

    # ---------------------------------------------------------------- nodos
    def prepare(state: TaskState) -> dict:
        wd = ws.planning_dir(p)  # el planificador solo lee el proyecto original
        return {**wd.to_state(), "retries": 0, "feedback": "", "cost_usd": 0.0, "status": "running", "spawned": [],
                "commits": [], "pushed": []}

    def isolate(state: TaskState) -> dict:
        wd = ws.isolate(p, state["task_id"], state["plan"].get("files", []))
        where = ", ".join(f"{r.rel}@{r.branch}" for r in wd.repos) or "in place"
        db.event(state["task_id"], "isolate", f"{wd.path} ({where})")
        return wd.to_state()

    def plan(state: TaskState) -> dict:
        out, cost = call(state, "planner", prompts.planner_prompt(state["requirement"], state["mode"]), prompts.PLAN_SCHEMA)
        return {"plan": out, "plan_hash": digest(out), "cost_usd": cost}

    def triage(state: TaskState) -> dict:
        """Solo en full: lo que necesita decisión va al backlog y la tarea sigue; lo crítico se registra y detiene."""
        if state["mode"] != "full":
            return {"critical": []}
        pl, tid = state["plan"], state["task_id"]
        crit = critical_reasons(pl, p)
        for reason in crit:
            db.add_backlog(p.slug, tid, "critical", reason, json.dumps(pl, ensure_ascii=False))
        for q in pl.get("questions", []):
            db.add_backlog(p.slug, tid, "question", q, "Supuestos aplicados: " + "; ".join(pl.get("assumptions", [])))
        upd: dict = {"critical": crit}
        adr = pl.get("adr", {})
        if adr.get("needed") and adr.get("title"):
            rec = AdrStore.for_project(p.slug).create(adr["title"], adr.get("context", ""), adr.get("decision", ""),
                                                      origin=f"tarea {tid} (full)")
            db.add_backlog(p.slug, tid, "decision", f"Revisar ADR {rec.number:04d}: {adr['title']}", str(rec.path))
            upd["adr"] = str(rec.path)
        return upd

    def gate_plan(state: TaskState) -> dict:
        crit = state.get("critical", [])
        if state["mode"] == "full" and not crit:
            return {"detail": "GATE-PLAN aprobado por el orquestador (full)"}
        decision = interrupt({"gate": "PLAN", "hash": state["plan_hash"], "plan": state["plan"], "critical": crit,
                              "warnings": critical_reasons(state["plan"], p) if not crit else []})
        ok, why = _decision_ok(decision, state["plan_hash"])
        if not ok:
            return {"status": "rejected", "detail": f"GATE-PLAN: {why}"}
        return {"detail": f"GATE-PLAN aprobado por {decision['by']}"}

    def implement(state: TaskState) -> dict:
        wd = _wd(state)
        baseline = state.get("baseline") or ({} if wd.isolated else ws.snapshot(wd.path))
        _, cost = call(state, "implementer",
                       prompts.implementer_prompt(state["requirement"], state["plan"], state.get("feedback", "")),
                       prompts.IMPL_SCHEMA)
        changed = ws.changed_files(wd, baseline, p.workspace.ignore)
        return {"baseline": baseline, "changed": changed, "violations": check_changes(p.permissions, changed),
                "cost_usd": cost}

    def checks(state: TaskState) -> dict:
        return {"checks": ws.run_checks(p, Path(state["workdir"]), CHECK_KINDS)}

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

    def escalate(state: TaskState) -> dict:
        """full: una violación de permisos es crítica. Se registra (una sola vez) antes de esperar a la persona."""
        for v in state.get("violations", []):
            db.add_backlog(p.slug, state["task_id"], "critical", f"violación de permisos: {v}")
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
        db.add_backlog(p.slug, state["task_id"], "deferred", f"No se cerró: {state['title']}",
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
            db.add_backlog(p.slug, state["task_id"], "decision", f"No se pudo actualizar {key} en Jira", str(e))

    def gate_close(state: TaskState) -> dict:
        if state["mode"] == "full":
            return {"detail": "GATE-CIERRE aprobado por el orquestador (full: comandos y revisión en verde)"}
        decision = interrupt({"gate": "CIERRE", "hash": state["diff_hash"], "changed": state.get("changed", []),
                              "push": _will_push(state["mode"]),
                              "checks": [{k: c[k] for k in ("component", "kind", "cmd", "ok")} for c in state.get("checks", [])],
                              "review": state["review"]})
        ok, why = _decision_ok(decision, state["diff_hash"])
        if not ok:
            return {"status": "rejected", "detail": f"GATE-CIERRE: {why}"}
        return {"detail": f"GATE-CIERRE aprobado por {decision['by']}"}

    def finalize(state: TaskState) -> dict:
        tid, mode, pl = state["task_id"], state["mode"], state.get("plan", {})
        upd: dict = {"status": "done"}
        adr = pl.get("adr", {})
        if adr.get("needed") and adr.get("title") and not state.get("adr"):
            rec = AdrStore.for_project(p.slug).create(adr["title"], adr.get("context", ""), adr.get("decision", ""),
                                                      origin=f"tarea {tid} ({mode})")
            upd["adr"] = str(rec.path)
        upd["spawned"] = _followups(state, pl.get("followups", []))
        if mode == "verify":
            upd["detail"] = "propuesta lista (verify: no se modificó nada)"
            _jira_report(state, f"[orq] Propuesta (verify): {pl.get('summary', '')}\n" +
                         "\n".join(f"- {s}" for s in pl.get("steps", [])))
            return upd
        wd = _wd(state)
        clipped = state.get("review", {}).get("clipped", [])
        if clipped and mode == "full":
            db.add_backlog(p.slug, tid, "decision", f"Revisar a mano {len(clipped)} archivo(s) demasiado grandes",
                           "\n".join(clipped))
        commits = (ws.commit(wd, f"{tid}: {state['title']}", state.get("changed", []))
                   if p.permissions.git != "none" and wd.isolated else [])
        upd["commits"] = commits
        if commits and _will_push(mode):
            upd["pushed"] = ws.push(wd, p.workspace.remote, commits)
            upd["detail"] = f"publicado en {p.workspace.remote}: {', '.join(upd['pushed'])}"
        elif wd.isolated:
            upd["detail"] = (f"cambio en la(s) rama(s) local(es) {', '.join(wd.branches)}" if commits
                             else "sin cambios que confirmar")
        else:
            upd["detail"] = "cambio aplicado en la copia de trabajo"
        _jira_report(state, f"[orq] Tarea terminada ({mode}): {upd['detail']}.\n{state.get('review', {}).get('summary', '')}",
                     transition=True)
        return upd

    def _will_push(mode: str) -> bool:
        return (p.permissions.git == "push_branch" and mode in p.permissions.push_modes and bool(p.workspace.remote)
                and p.workspace.isolation != "in_place")

    def _followups(state: TaskState, followups: list[dict]) -> list[str]:
        spawned: list[str] = []
        for i, f in enumerate(followups):
            title, req = f.get("title", "").strip(), f.get("requirement", "").strip()
            if not title:
                continue
            auto = state["mode"] == "full" and not f.get("needs_decision") and "full" in p.permissions.modes \
                and len(spawned) < p.gates.max_auto_tasks
            if auto:
                child = f"T-{datetime.now():%Y%m%d-%H%M%S}-{i}-{slugify(title)[:20]}"
                db.create_task(child, p.slug, title, req or title, "full", parent=state["task_id"])
                spawned.append(child)
            else:
                db.add_backlog(p.slug, state["task_id"], "followup", title, req)
        return spawned

    # ---------------------------------------------------------------- rutas
    def after_triage(state: TaskState) -> str:
        return "finalize" if state["mode"] == "verify" else "gate_plan"

    def after_gate_plan(state: TaskState) -> str:
        return END if state.get("status") == "rejected" else "isolate"

    def after_implement(state: TaskState) -> str:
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
        return "gate_close" if state["review"]["ok"] else "retry_review"

    def after_human(state: TaskState) -> str:
        return END if state.get("status") == "aborted" else "implement"

    def after_close(state: TaskState) -> str:
        return END if state.get("status") == "rejected" else "finalize"

    g = StateGraph(TaskState)
    for name, fn in (("prepare", prepare), ("plan", plan), ("triage", triage), ("gate_plan", gate_plan),
                     ("isolate", isolate), ("implement", implement), ("checks", checks), ("retry_checks", retry_checks), ("review", review),
                     ("retry_review", retry_review), ("escalate", escalate), ("human", human), ("defer", defer),
                     ("gate_close", gate_close), ("finalize", finalize)):
        g.add_node(name, fn)
    g.add_edge(START, "prepare")
    g.add_edge("prepare", "plan")
    g.add_edge("plan", "triage")
    g.add_conditional_edges("triage", after_triage, ["finalize", "gate_plan"])
    g.add_conditional_edges("gate_plan", after_gate_plan, ["isolate", END])
    g.add_edge("isolate", "implement")
    g.add_conditional_edges("implement", after_implement, ["escalate", "human", "checks"])
    g.add_conditional_edges("checks", after_checks, ["review", "retry_checks"])
    g.add_conditional_edges("retry_checks", after_retry, ["implement", "human", "defer"])
    g.add_conditional_edges("review", after_review, ["gate_close", "retry_review"])
    g.add_conditional_edges("retry_review", after_retry, ["implement", "human", "defer"])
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
        return {"status": "waiting_gate", "gate": gate, "values": values}
    status = values.get("status", "running")
    if not snap.next and status == "running":
        status = "failed"
    ctx.db.set_status(task_id, status, values.get("detail", ""))
    return {"status": status, "gate": None, "values": values}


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
    if row["status"] != "pending":
        raise OrqError(f"la tarea {task_id} está en {row['status']}: usa `orq gate` para reanudarla")
    if row["mode"] not in ctx.profile.permissions.modes:
        raise OrqError(f"el proyecto {ctx.profile.slug} no permite el modo {row['mode']}")
    ctx.db.set_status(task_id, "running")
    return _invoke(ctx, task_id, {"task_id": task_id, "mode": row["mode"], "title": row["title"],
                                  "requirement": row["requirement"], "jira_key": row["jira_key"]})


def resume(ctx: Ctx, task_id: str, decision: dict) -> dict:
    row = ctx.db.task(task_id)
    if row["status"] != "waiting_gate":
        raise OrqError(f"la tarea {task_id} no espera ningún gate (estado {row['status']})")
    ctx.db.event(task_id, "decision", json.dumps({k: v for k, v in decision.items() if k != "feedback"}))
    return _invoke(ctx, task_id, Command(resume=decision))


def autopilot(ctx: Ctx, max_tasks: int | None = None, on_result=None) -> list[tuple[str, dict]]:
    """Modo full desde el chat: ejecuta las tareas `full` pendientes del proyecto, incluidas las que el propio orquestador
    se lance al terminar otras. Una tarea crítica se queda esperando a la persona y el resto sigue."""
    limit = ctx.profile.gates.max_auto_tasks if max_tasks is None else max_tasks
    done: list[tuple[str, dict]] = []
    if ctx.profile.jira.enabled and ctx.profile.jira.auto_label:
        from .intake import pull_auto
        try:
            pull_auto(ctx.db, ctx.profile, ctx.jira_factory(ctx.profile.jira))
        except OrqError as e:
            ctx.db.add_backlog(ctx.profile.slug, None, "critical", "no se pudieron leer los tickets de Jira", str(e))
    modes = {"full", ctx.profile.jira.auto_mode} if ctx.profile.jira.enabled else {"full"}
    while len(done) < max(limit, 1):
        rows = [r for r in ctx.db.pending(ctx.profile.slug) if r["mode"] in modes]
        if not rows:
            break
        tid = rows[0]["id"]
        try:
            res = start(ctx, tid)
        except OrqError as e:
            ctx.db.add_backlog(ctx.profile.slug, tid, "critical", f"falló la ejecución: {e}")
            res = {"status": "failed", "gate": None, "values": {"detail": str(e)}}
        done.append((tid, res))
        if on_result:
            on_result(tid, res)
    return done


def mermaid() -> str:
    from .runner import FakeRunner
    dummy = ProjectProfile(name="x", slug="x", root=".", architecture="otro")
    return build(Ctx(dummy, FakeRunner(), None), None).get_graph().draw_mermaid()  # type: ignore[arg-type]

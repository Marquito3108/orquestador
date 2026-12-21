"""Product owner: consulta la solicitud y la fuente de verdad antes de dejar una nota abierta.

No cambia el recorrido de la tarea. Solo decide si el elemento queda en el backlog abierto.
"""
from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any

from . import lucene_index, prompts
from .errors import OrqError
from .permissions import grant_for
from .runner import AgentCall

VERDICTS = ("vigente", "resuelta", "sin_respaldo")


@dataclass
class Verdict:
    verdict: str
    title: str
    detail: str
    reason: str
    cost_usd: float = 0.0

    @property
    def open(self) -> bool:
        return self.verdict == "vigente"


# Registros de lo que pasó con la spec o con un agente: no son dudas de producto. Que el id esté en la spec no los
# responde, al contrario: es lo que los hace visibles (ADR 0019 y 0021; ADR 0028).
GAP = "Hueco de trazabilidad: "
OUT_OF_SCOPE = "Fuera de alcance: "
BLOCKED = "Bloqueado: "
RECORDS = (GAP, OUT_OF_SCOPE, BLOCKED)


def may_drop(kind: str, title: str) -> bool:
    """Dudas de producto. Un paro, un fallo, un registro de trazabilidad o un motivo ya dado por el chat no se cierra
    solo."""
    if title.startswith(RECORDS):
        return False
    if kind in ("question", "followup"):
        return True
    return kind == "decision" and (title.startswith("UX pide cambios") or title.startswith("Revisar ADR"))


def review(ctx: Any, task_id: str | None, kind: str, title: str, detail: str, requirement: str,
           derived: dict | None = None) -> Verdict:
    profile = ctx.profile
    files = list((derived or {}).get("files") or [])
    query = lucene_index.source_query(title, detail, requirement, profile)
    if files:
        query = (query + " " + " ".join(files)).strip()
    source = lucene_index.excerpts(profile, query, limit=8) if query else ""
    system = prompts.system_prompt("po", profile)
    if derived is not None:
        prompt = prompts.derived_prompt(title, requirement, files, list(derived.get("changed") or []),
                                        str(derived.get("open_work") or ""), source)
        system += ("\n\nEste candidato es un seguimiento para una tarea nueva. No lo cierres solo porque "
                   "el requerimiento original no lo nombra.")
    else:
        prompt = prompts.po_prompt(requirement, kind, title, detail, source)
    if task_id and ctx.progress:
        ctx.progress(task_id, f"po empieza (tope {profile.models.timeout_for('po')}s)")
    res = ctx.runner.run(AgentCall(
        role="po", prompt=prompt, system=system,
        cwd=profile.root_path, grant=grant_for("po", profile), model=profile.models.po,
        schema=prompts.PO_SCHEMA, timeout_s=profile.models.timeout_for("po"), task_id=task_id or ""))
    out = res.output if isinstance(res.output, dict) else {}
    verdict = out.get("verdict", "vigente")
    if verdict not in VERDICTS:
        verdict = "vigente"
    decided = Verdict(verdict=verdict, title=str(out.get("title") or "").strip(),
                      detail=str(out.get("detail") or "").strip(), reason=str(out.get("reason") or "").strip(),
                      cost_usd=float(res.cost_usd or 0))
    if task_id:
        ctx.db.event(task_id, "po", json.dumps(
            {"verdict": decided.verdict, "kind": kind, "title": title, "reason": decided.reason},
            ensure_ascii=False)[:2000])
        if ctx.progress:
            ctx.progress(task_id, f"po terminó · {decided.verdict}")
    return decided


def admit(ctx: Any, task_id: str | None, kind: str, title: str, detail: str = "") -> int | None:
    """Consulta al PO y anota el backlog. Devuelve el id si el elemento queda abierto."""
    requirement = ""
    if task_id:
        row = ctx.db.task(task_id, required=False)
        if row is not None:
            requirement = row["requirement"] or ""
    try:
        verdict = review(ctx, task_id, kind, title, detail, requirement)
    except OrqError as e:
        if task_id:
            ctx.db.event(task_id, "po", f"no disponible, se anota igual: {e}")
        return ctx.db.add_backlog(ctx.profile.slug, task_id, kind, title, detail)
    if task_id and verdict.cost_usd:
        row = ctx.db.task(task_id, required=False)
        if row is not None:
            ctx.db.set_cost(task_id, float(row["cost_usd"] or 0) + verdict.cost_usd)
    drop = not verdict.open and may_drop(kind, title)
    final_title = (verdict.title or title) if (verdict.open and may_drop(kind, title)) else title
    final_detail = (verdict.detail or detail) if (verdict.open and may_drop(kind, title)) else detail
    item_id = ctx.db.add_backlog(ctx.profile.slug, task_id, kind, final_title, final_detail)
    if not drop:
        return item_id
    why = verdict.reason or ("la fuente ya lo responde" if verdict.verdict == "resuelta" else "sin respaldo en lo declarado")
    ctx.db.resolve_backlog(item_id, f"PO ({verdict.verdict}): {why}")
    if task_id and ctx.progress:
        ctx.progress(task_id, f"po cerró [{kind}] {title}")
    return None

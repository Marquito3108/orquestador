"""Reabrir reinicia la huella y el tiempo, y el PO no cierra registros (ADR 0028)."""
import sys

from conftest import plan, writer

from orquestador.graph import reopen_note, resume, start
from orquestador.po import may_drop
from orquestador.profile import Commands, Component

PY = f'"{sys.executable}"'


def count(ctx, role):
    return sum(1 for c in ctx.runner.calls if c.role == role)


def approve(res):
    return {"decision": "approve", "hash": res["gate"]["hash"][:8], "by": "persona"}


def failing_check(tmp_path):
    """Un test que siempre falla con una salida distinta: no hay estancamiento, solo gasto de tiempo.

    Solo letras g-v: la huella del fallo ignora números y hashes, y con ellos dos fallos podían verse iguales."""
    script = tmp_path / "t.py"
    script.write_text("import sys, uuid\nprint('fallo', ''.join(chr(103 + int(c, 16)) for c in uuid.uuid4().hex))\nsys.exit(1)\n", encoding="utf-8")
    return [Component(name="app", path=".", kind="backend", commands=Commands(test=f'{PY} "{script}"'))]


def slow_writer(ctx_ref):
    def run(call):
        ctx_ref["ctx"].db.add_active(call.task_id, 120)  # simula dos minutos de trabajo
        return writer()(call)
    return run


def test_r01_records_are_never_dropped_by_the_po():
    for title in ("Hueco de trazabilidad: REQ-1 sin prueba", "Fuera de alcance: US-2", "Bloqueado: tester: sin seed"):
        assert not may_drop("question", title)
    assert may_drop("question", "¿Qué formato de fechas?")  # una duda de producto sí se puede cerrar


def test_r02_blocked_stays_open_even_if_the_po_says_resolved(ctx_factory):
    def impl(call):
        writer()(call)
        return {"summary": "ok", "files": ["nuevo.py"], "verified": [], "blocked": ["falta la tabla"]}
    po = {"verdict": "resuelta", "title": "otro", "detail": "otro", "reason": "la spec lo cubre"}
    ctx = ctx_factory({"planner": plan(), "implementer": impl, "po": po})
    ctx.db.create_task("R2", "demo", "t", "req", "full")
    assert start(ctx, "R2")["status"] == "done"
    assert [r["title"] for r in ctx.db.backlog("demo") if r["task_id"] == "R2"] == ["Bloqueado: implementer: falta la tabla"]


def test_r03_reopen_resets_the_failure_print_and_asks_for_another_approach(ctx_factory):
    review = {"approved": False, "summary": "no valida la entrada",
              "findings": [{"severity": "major", "file": "nuevo.py", "message": "no valida la entrada"}]}
    ctx = ctx_factory({"planner": plan(), "implementer": writer(), "reviewer": review})
    ctx.db.create_task("R3", "demo", "t", "req", "full")
    res = start(ctx, "R3")
    assert res["status"] == "deferred" and count(ctx, "reviewer") == 2
    assert "mismo fallo" in ctx.db.task("R3")["detail"]  # defer conserva el motivo
    res = start(ctx, "R3")
    # Sin reiniciar la huella, la primera revisión tras reabrir cortaba de inmediato (3). Ahora tiene su vuelta (4).
    assert res["status"] == "deferred" and count(ctx, "reviewer") == 4
    reopened = [c for c in ctx.runner.calls if c.role == "implementer"][2]
    assert "no repitas ese enfoque" in reopened.prompt


def test_r04_reopen_counts_the_task_time_from_the_reopening(ctx_factory, tmp_path):
    ref = {}
    ctx = ctx_factory({"planner": plan(), "implementer": slow_writer(ref)}, components=failing_check(tmp_path))
    ref["ctx"] = ctx
    ctx.profile.gates.max_retries = 5
    ctx.profile.gates.max_task_minutes = 3
    ctx.db.create_task("R4", "demo", "t", "req", "full")
    assert start(ctx, "R4")["status"] == "deferred" and count(ctx, "implementer") == 2  # 2 min, luego 4 ≥ 3
    assert "se agotó el tiempo" in ctx.db.task("R4")["detail"]
    assert start(ctx, "R4")["status"] == "deferred"
    assert count(ctx, "implementer") == 4  # tras reabrir, otra vez 2 vueltas (antes: 1)
    assert ctx.db.task("R4")["active_s"] >= 480  # el total se conserva


def test_r05_human_retry_also_counts_time_from_the_decision(ctx_factory, tmp_path):
    ref = {}
    ctx = ctx_factory({"planner": plan(), "implementer": slow_writer(ref)}, components=failing_check(tmp_path))
    ref["ctx"] = ctx
    ctx.profile.gates.max_retries = 5
    ctx.profile.gates.max_task_minutes = 3
    ctx.db.create_task("R5", "demo", "t", "req", "supervised")
    res = resume(ctx, "R5", approve(start(ctx, "R5")))  # aprueba el plan
    assert res["gate"]["gate"] == "HUMAN" and count(ctx, "implementer") == 2
    res = resume(ctx, "R5", approve(res))
    assert res["gate"]["gate"] == "HUMAN" and count(ctx, "implementer") == 4


def test_r06_reopen_note():
    assert "no repitas" not in reopen_note("enviada al backlog tras 3 intentos: revisión no aprobada (intento 3)")
    note = reopen_note("enviada al backlog tras 2 intentos: el mismo fallo se repitió dos vueltas seguidas")
    assert "Quedó deferred por:" in note and "no repitas ese enfoque" in note

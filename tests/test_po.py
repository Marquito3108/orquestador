"""El PO consulta la solicitud y la fuente de verdad antes de dejar una nota abierta."""
from conftest import plan, writer

from orquestador.graph import start
from orquestador.po import may_drop
from orquestador.profile import save


def _po(verdict, reason, title="", detail=""):
    def run(call):
        run.calls.append(call)
        return {"verdict": verdict, "title": title, "detail": detail, "reason": reason}
    run.calls = []
    return run


def test_may_drop_only_product_notes():
    assert may_drop("question", "¿Color?") and may_drop("followup", "Hacer B")
    assert may_drop("decision", "UX pide cambios: falta el vacío")
    assert may_drop("decision", "Revisar ADR 0002: Usar ISO")
    assert not may_drop("critical", "plan de riesgo alto")
    assert not may_drop("deferred", "No se cerró: t")
    assert not may_drop("decision", "Reintento tras fallo en implement")


def test_po_closes_a_question_the_spec_already_answers(ctx_factory, repo):
    docs = repo / "docs"
    docs.mkdir()
    (docs / "spec.md").write_text("La fuente de verdad dice: el formato de fechas es FECHA-ISO.\n", encoding="utf-8")
    po = _po("resuelta", "la spec ya fija FECHA-ISO")
    ctx = ctx_factory({"planner": plan(questions=["¿Qué formato de fechas?"]), "implementer": writer(), "po": po})
    ctx.profile = ctx.profile.model_copy(update={"corpus": ["docs"]})
    save(ctx.profile)
    ctx.db.create_task("P1", "demo", "Fechas", "implementar el listado de fechas", "full")
    res = start(ctx, "P1")
    assert res["status"] == "done"
    assert "implementer" in [c.role for c in ctx.runner.calls]
    call = po.calls[0]
    assert call.model == "sonnet" and "PRODUCT OWNER" in call.system
    assert "Read" in call.grant.tools and "Grep" in call.grant.tools and "Edit" not in call.grant.tools
    assert "implementar el listado de fechas" in call.prompt
    assert "¿Qué formato de fechas?" in call.prompt
    assert "docs/spec.md" in call.prompt and "FECHA-ISO" in call.prompt
    assert "aunque la solicitud de esta tarea no la repita" in call.system
    assert ctx.db.backlog("demo") == []
    closed = ctx.db.backlog("demo", status=None)
    assert closed[0]["status"] == "resolved" and "resuelta" in closed[0]["resolution"]
    assert closed[0]["title"] == "¿Qué formato de fechas?"


def test_po_keeps_and_can_rephrase_an_open_question(ctx_factory, repo):
    po = _po("vigente", "la solicitud no lo dice", title="Definir el formato de fechas", detail="No está en la fuente.")
    ctx = ctx_factory({"planner": plan(questions=["¿Qué formato de fechas?"], assumptions=["ISO"]),
                       "implementer": writer(), "po": po})
    ctx.db.create_task("P2", "demo", "Fechas", "pintar el listado", "full")
    assert start(ctx, "P2")["status"] == "done"
    assert "no tiene documentos declarados" in po.calls[0].prompt
    assert "pintar el listado" in po.calls[0].prompt
    row = ctx.db.backlog("demo")[0]
    assert row["kind"] == "question" and row["title"] == "Definir el formato de fechas"
    assert row["detail"] == "No está en la fuente."


def test_po_cannot_close_a_critical_stop(ctx_factory):
    po = _po("resuelta", "la spec no habla de riesgo", title="ignorar", detail="no")
    ctx = ctx_factory({"planner": plan(risk="high"), "po": po})
    ctx.db.create_task("P3", "demo", "t", "no tocar datos de producción", "full")
    res = start(ctx, "P3")
    assert res["status"] == "waiting_gate" and res["gate"]["critical"] == ["plan de riesgo alto"]
    assert "no tocar datos de producción" in po.calls[0].prompt
    rows = ctx.db.backlog("demo")
    assert [(r["kind"], r["title"]) for r in rows] == [("critical", "plan de riesgo alto")]


def test_po_closes_a_followup_without_backing_and_verify_still_finishes(ctx_factory):
    po = _po("sin_respaldo", "la solicitud no pide caché")
    ctx = ctx_factory({"planner": plan(followups=[{"title": "Agregar caché", "requirement": "cache", "needs_decision": True}]),
                       "po": po})
    ctx.db.create_task("P4", "demo", "Listar", "listar usuarios", "verify")
    assert start(ctx, "P4")["status"] == "done"
    assert ctx.db.backlog("demo") == []
    closed = ctx.db.backlog("demo", status=None)[0]
    assert closed["kind"] == "followup" and "sin_respaldo" in closed["resolution"]
    assert "Agregar caché" in po.calls[0].prompt and "listar usuarios" in po.calls[0].prompt

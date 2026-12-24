"""El revisor de seguridad y los ADR del proyecto siguen las reglas del flujo (ADR 0039)."""
import pytest
from conftest import plan, writer
from pydantic import ValidationError

from orquestador.graph import resume, start
from orquestador.profile import Models

FILES = ["app.py", "tests/test_app.py"]
ADR = {"needed": True, "title": "Usar ISO", "context": "c", "decision": "d", "consequences": "e"}


def approve(res):
    return {"decision": "approve", "hash": res["gate"]["hash"][:8], "by": "persona"}


def rejects(message="no comprueba el rol", file="app.py"):
    return {"approved": False, "summary": "riesgo", "traces": [], "lessons": [],
            "findings": [{"severity": "major", "file": file, "message": message}]}


def roles(ctx):
    return [c.role for c in ctx.runner.calls]


def agents(**kw):
    return {"planner": plan(files=FILES), "implementer": writer("app.py"), "tester": writer("tests/test_app.py"), **kw}


def test_s01_same_security_failure_twice_stops_retrying(ctx_factory):
    ctx = ctx_factory(agents(security=rejects()))
    ctx.db.create_task("S1", "demo", "t", "req", "supervised")
    res = resume(ctx, "S1", approve(start(ctx, "S1")))
    assert res["gate"]["gate"] == "HUMAN" and "mismo fallo" in res["gate"]["reason"]
    assert roles(ctx).count("security") == 2


def test_s02_security_retry_only_rewrites_the_zone_it_points_to(ctx_factory):
    ctx = ctx_factory(agents(security=lambda call: rejects() if roles(ctx).count("security") <= 1 else
                             {"approved": True, "summary": "ok", "findings": [], "traces": [], "lessons": []}))
    ctx.db.create_task("S2", "demo", "t", "req", "full")
    assert start(ctx, "S2")["status"] == "done"
    assert roles(ctx).count("implementer") == 2 and roles(ctx).count("tester") == 1


def test_s03_timeouts_accept_security():
    assert Models(timeouts={"security": 300}).timeout_for("security") == 300
    with pytest.raises(ValidationError):
        Models(timeouts={"otro": 300})


def test_s04_reopening_a_deferred_task_keeps_its_adr(ctx_factory):
    ctx = ctx_factory({"planner": plan(adr=ADR), "implementer": writer(), "security": rejects(file="nuevo.py")})
    ctx.db.create_task("S4", "demo", "t", "req", "full")
    first = start(ctx, "S4")
    assert first["status"] == "deferred" and first["values"]["adr"].startswith("docs/adr/0001-")
    again = start(ctx, "S4")
    assert again["values"]["adr"] == first["values"]["adr"]
    assert [f for f in again["values"]["changed"] if f.startswith("docs/adr/")] == [first["values"]["adr"]]

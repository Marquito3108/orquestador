"""Agentes por zona, sobre los modos verify / supervised / full."""
import pytest
from conftest import plan, writer

from orquestador.errors import OrqError
from orquestador.graph import resume, start
from orquestador.owners import owner_of, split
from orquestador.profile import Component


def approve(res):
    return {"decision": "approve", "hash": res["gate"]["hash"][:8], "by": "persona"}


def test_owner_of_routes():
    assert owner_of("src/app.py") == "implementer"
    assert owner_of("tests/test_app.py") == "tester" and owner_of("app.spec.ts") == "tester"
    assert owner_of("e2e/login.spec.ts") == "e2e" and owner_of("cypress/home.cy.ts") == "e2e"
    assert owner_of("Dockerfile") == "devops" and owner_of(".github/workflows/ci.yml") == "devops"
    assert split(["a.py", "tests/t.py", "e2e/a.ts", "infra/main.tf"]) == {
        "implementer": ["a.py"], "tester": ["tests/t.py"], "e2e": ["e2e/a.ts"], "devops": ["infra/main.tf"]}


def test_plan_without_files_still_calls_the_implementer(ctx_factory):
    ctx = ctx_factory({"planner": plan(files=[])})
    ctx.db.create_task("Z0", "demo", "t", "req", "full")
    res = start(ctx, "Z0")
    assert res["status"] == "done", res.get("values", {}).get("detail")
    assert "implementer" in [c.role for c in ctx.runner.calls]


def test_full_calls_only_the_owners_of_the_plan(ctx_factory):
    ctx = ctx_factory({"planner": plan(files=["app.py", "tests/test_app.py", "Dockerfile"]), "implementer": writer("app.py")})
    ctx.db.create_task("Z1", "demo", "t", "req", "full")
    res = start(ctx, "Z1")
    assert res["status"] == "done"
    assert [c.role for c in ctx.runner.calls] == ["explorer", "planner", "implementer", "tester", "devops", "reviewer",
                                                   "security"]
    def zone(role):
        return ctx.runner.calls[[c.role for c in ctx.runner.calls].index(role)].prompt.split("Archivos de tu zona")[1]
    assert "- app.py" in zone("implementer") and "test_app" not in zone("implementer")
    assert "- tests/test_app.py" in zone("tester") and "- Dockerfile" in zone("devops")


def test_tester_timeout_retries_only_the_tester(ctx_factory):
    seen = {"implementer": 0, "tester": 0}

    def impl(call):
        seen["implementer"] += 1
        return writer("app.py")(call)

    def tester(call):
        seen["tester"] += 1
        if seen["tester"] == 1:
            (call.cwd / "tests").mkdir(exist_ok=True)
            (call.cwd / "tests" / "test_app.py").write_text("parcial\n", encoding="utf-8")
            raise OrqError("tester: el agente superó 1200s")
        assert (call.cwd / "tests" / "test_app.py").read_text(encoding="utf-8") == "parcial\n"
        return {"summary": "ok", "files": ["tests/test_app.py"]}

    ctx = ctx_factory({"planner": plan(files=["app.py", "tests/test_app.py"]), "implementer": impl, "tester": tester})
    ctx.db.create_task("ZT", "demo", "t", "req", "full")
    with pytest.raises(OrqError, match="tester"):
        start(ctx, "ZT")
    assert ctx.db.task("ZT")["status"] == "failed"
    res = start(ctx, "ZT")
    assert res["status"] == "done", res.get("values", {}).get("detail")
    assert seen == {"implementer": 1, "tester": 2}
    assert any("Reintento tras fallo en tester" in r["title"] for r in ctx.db.backlog("demo"))


def test_writer_outside_its_zone_is_only_a_warning(ctx_factory):
    """Cambiar un archivo de otra zona, si el perfil lo permite, no frena la tarea: queda como aviso."""
    def impl(call):
        (call.cwd / "tests").mkdir()
        (call.cwd / "tests" / "test_app.py").write_text("x = 1\n", encoding="utf-8")
        return {"summary": "me salí", "files": ["tests/test_app.py"]}

    ctx = ctx_factory({"planner": plan(files=["app.py"]), "implementer": impl})
    ctx.db.create_task("Z2", "demo", "t", "req", "supervised")
    res = start(ctx, "Z2")
    assert res["gate"]["gate"] != "HUMAN" or not res["gate"].get("violations"), res["gate"]
    state = ctx.graph_state("Z2") if hasattr(ctx, "graph_state") else None
    assert state is None or any("tester" in n for n in state.get("zone_notes", []))


def test_writer_touching_protected_path_is_still_a_violation(ctx_factory):
    def impl(call):
        (call.cwd / ".env").write_text("K=1\n", encoding="utf-8")
        return {"summary": "secreto", "files": [".env"]}

    ctx = ctx_factory({"planner": plan(files=["app.py"]), "implementer": impl})
    ctx.db.create_task("Z2b", "demo", "t", "req", "full")
    res = start(ctx, "Z2b")
    assert res["gate"]["gate"] == "HUMAN" and any(".env" in v for v in res["gate"]["violations"])


def test_test_support_files_belong_to_the_tester():
    for f in ("conftest.py", "src/__mocks__/api.ts", "web/jest.config.ts", "src/setupTests.ts", "app/__snapshots__/a.snap",
              "src/test/fixtures/u.json", "src/main/FooTests.java", "playwright.config.ts"):
        assert owner_of(f) == "tester", f
    assert owner_of("src/app.py") == "implementer" and owner_of("src/mockingbird.py") == "implementer"


def test_test_outputs_are_ignored_by_default():
    from orquestador.permissions import matches
    from orquestador.profile import Workspace
    ws = Workspace(ignore=["custom/**"])
    for f in ("web/coverage/lcov.info", "api/target/classes/A.class", "test-results/a.xml", "htmlcov/index.html", "custom/x"):
        assert matches(f, ws.ignore), f
    assert not matches("web/src/__snapshots__/a.snap", ws.ignore)


def test_ux_warns_in_supervised_and_goes_to_backlog_in_full(ctx_factory):
    front = [Component(name="web", path=".", kind="frontend", languages=["typescript"])]
    ux = {"verdict": "changes_needed", "summary": "falta el estado vacío"}
    sup = ctx_factory({"planner": plan(), "ux": ux}, components=front)
    sup.db.create_task("Z3", "demo", "t", "req", "supervised")
    res = start(sup, "Z3")
    assert res["gate"]["gate"] == "PLAN" and any("estado vacío" in w for w in res["gate"]["warnings"])
    assert [c.role for c in sup.runner.calls] == ["explorer", "planner", "ux"]

    full = ctx_factory({"planner": plan(), "implementer": writer(), "ux": ux}, components=front)
    full.db.create_task("Z4", "demo", "t", "req", "full")
    res = start(full, "Z4")
    assert res["status"] == "done"  # UX no es crítico: full no se detiene
    assert any(r["kind"] == "decision" and "estado vacío" in r["title"] for r in full.db.backlog("demo"))


def test_chat_plan_skips_explorer_and_ux(ctx_factory):
    ctx = ctx_factory({"implementer": writer()})
    ctx.db.create_task("Z5", "demo", "t", "req", "supervised", plan=plan())
    res = start(ctx, "Z5")
    assert [c.role for c in ctx.runner.calls] == []
    assert resume(ctx, "Z5", approve(res))["gate"]["gate"] == "CIERRE"

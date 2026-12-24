"""Matriz docs/pruebas/matriz-gate-plan-y-opusplan.md: opusplan, rechazar, pedir otro plan, editarlo y planes del chat."""
import json
import sqlite3
import subprocess

import pytest
from conftest import plan, writer
from rich.console import Console

from orquestador import paths
from orquestador.cli import main
from orquestador.db import Db
from orquestador.errors import OrqError
from orquestador.graph import resume, start
from orquestador.init import DefaultsAsker, run_init
from orquestador.profile import save


def approve(res, by="persona"):
    return {"decision": "approve", "hash": res["gate"]["hash"][:8], "by": by}


def revise(res, feedback, by="persona"):
    return {"decision": "revise", "hash": res["gate"]["hash"][:8], "by": by, "feedback": feedback}


def edit(res, new_plan, by="persona"):
    return {"decision": "edit", "hash": res["gate"]["hash"][:8], "by": by, "plan": new_plan}


def planner_seq(*plans):
    it = iter(plans)
    return lambda call: next(it)


def roles(ctx):
    return [c.role for c in ctx.runner.calls]


def branches(repo):
    return subprocess.run(["git", "branch", "--list", "orq/*"], cwd=repo, capture_output=True, text=True).stdout.split()


def open_backlog(ctx):
    return [(r["kind"], r["title"]) for r in ctx.db.backlog("demo")]


# ---------------------------------------------------------------- modelos

def test_m01_init_defaults_to_opusplan(repo):
    p = run_init(repo, DefaultsAsker({"Motor de agentes": "fake"}), Console(quiet=True))
    assert (p.models.planner, p.models.implementer, p.models.reviewer) == ("opus", "sonnet", "sonnet")
    assert p.models.preset == "opusplan"


@pytest.mark.parametrize("answers, expected", [
    ({"Modelos por rol": "opus"}, ("opus", "opus", "opus")),
    ({"Modelos por rol": "sonnet"}, ("sonnet", "sonnet", "sonnet")),
    ({"Modelos por rol": "personalizado", "Modelo del planificador": "opus", "Modelo del implementador": "haiku",
      "Modelo del revisor": "opus"}, ("opus", "haiku", "opus")),
])
def test_m02_init_model_presets(repo, answers, expected):
    p = run_init(repo, DefaultsAsker({"Motor de agentes": "fake", **answers}), Console(quiet=True), force=True)
    assert (p.models.planner, p.models.implementer, p.models.reviewer) == expected
    assert p.models.preset == (answers["Modelos por rol"] if answers["Modelos por rol"] != "personalizado"
                               else "personalizado")


def test_m03_opusplan_models_per_role(ctx_factory):
    ctx = ctx_factory({"planner": plan(), "implementer": writer()})
    ctx.db.create_task("M3", "demo", "t", "req", "full")
    assert start(ctx, "M3")["status"] == "done"
    assert {c.role: c.model for c in ctx.runner.calls} == {"explorer": "sonnet", "planner": "opus",
                                                           "implementer": "sonnet", "reviewer": "sonnet",
                                                           "security": "sonnet"}


# ---------------------------------------------------------------- rechazar

def test_r01_reject_plan_creates_nothing(ctx_factory, repo):
    ctx = ctx_factory({"planner": plan(), "implementer": writer()})
    ctx.db.create_task("R1", "demo", "t", "req", "supervised")
    start(ctx, "R1")
    res = resume(ctx, "R1", {"decision": "reject", "hash": "", "by": "persona", "reason": "no es lo que pedí"})
    assert res["status"] == "rejected" and "no es lo que pedí" in res["values"]["detail"]
    assert roles(ctx) == ["explorer", "planner"]
    assert branches(repo) == [] and not (paths.worktrees_dir("demo") / "R1").exists()


def test_r03_reject_critical_full_plan(ctx_factory):
    ctx = ctx_factory({"planner": plan(risk="high")})
    ctx.db.create_task("R3", "demo", "t", "req", "full")
    start(ctx, "R3")
    res = resume(ctx, "R3", {"decision": "reject", "hash": "", "by": "persona", "reason": "demasiado riesgo"})
    assert res["status"] == "rejected"
    assert open_backlog(ctx) == [("critical", "plan de riesgo alto")]


# ---------------------------------------------------------------- revise

def test_v01_revise_replans_with_feedback(ctx_factory):
    ctx = ctx_factory({"planner": planner_seq(plan(summary="plan uno"), plan(summary="plan dos"))})
    ctx.db.create_task("V1", "demo", "t", "req", "supervised")
    first = start(ctx, "V1")
    res = resume(ctx, "V1", revise(first, "usa pruebas parametrizadas"))
    assert res["status"] == "waiting_gate" and res["gate"]["gate"] == "PLAN"
    assert res["gate"]["plan"]["summary"] == "plan dos" and res["gate"]["round"] == 1
    assert res["gate"]["hash"] != first["gate"]["hash"]
    replans = [c for c in ctx.runner.calls if c.role == "planner"]
    assert "plan uno" in replans[1].prompt and "usa pruebas parametrizadas" in replans[1].prompt
    assert "Contexto del explorador" in replans[0].prompt


def test_v02_approve_revised_plan_is_implemented(ctx_factory):
    ctx = ctx_factory({"planner": planner_seq(plan(summary="plan uno"), plan(summary="plan dos")),
                       "implementer": writer()})
    ctx.db.create_task("V2", "demo", "t", "req", "supervised")
    res = resume(ctx, "V2", revise(start(ctx, "V2"), "otra cosa"))
    res = resume(ctx, "V2", approve(res))
    impl = [c for c in ctx.runner.calls if c.role == "implementer"][0]
    assert "plan dos" in impl.prompt and "plan uno" not in impl.prompt
    assert resume(ctx, "V2", approve(res))["status"] == "done"


def test_v03_old_hash_after_revise_is_refused(ctx_factory):
    ctx = ctx_factory({"planner": planner_seq(plan(summary="a"), plan(summary="b"))})
    ctx.db.create_task("V3", "demo", "t", "req", "supervised")
    first = start(ctx, "V3")
    resume(ctx, "V3", revise(first, "cambia"))
    with pytest.raises(OrqError, match="no es el del GATE-PLAN"):
        resume(ctx, "V3", approve(first))
    assert ctx.db.task("V3")["status"] == "waiting_gate"


def test_v04_revise_requires_feedback(ctx_factory):
    ctx = ctx_factory({"planner": plan()})
    ctx.db.create_task("V4", "demo", "t", "req", "supervised")
    res = start(ctx, "V4")
    with pytest.raises(OrqError, match="observaciones"):
        resume(ctx, "V4", revise(res, "  "))
    assert ctx.db.task("V4")["status"] == "waiting_gate" and roles(ctx) == ["explorer", "planner"]


def test_v05_revise_only_on_plan_gate(ctx_factory):
    ctx = ctx_factory({"planner": plan(), "implementer": writer()})
    ctx.db.create_task("V5", "demo", "t", "req", "supervised")
    res = resume(ctx, "V5", approve(start(ctx, "V5")))
    assert res["gate"]["gate"] == "CIERRE"
    with pytest.raises(OrqError, match="solo aplica al GATE-PLAN"):
        resume(ctx, "V5", revise(res, "rehaz"))
    with pytest.raises(OrqError, match="solo aplica al GATE-PLAN"):
        resume(ctx, "V5", edit(res, plan()))


def test_v06_revision_limit(ctx_factory):
    ctx = ctx_factory({"planner": planner_seq(plan(summary="a"), plan(summary="b"), plan(summary="c"))})
    ctx.profile.gates.max_plan_revisions = 1
    ctx.db.create_task("V6", "demo", "t", "req", "supervised")
    res = resume(ctx, "V6", revise(start(ctx, "V6"), "uno"))
    assert res["gate"]["revisions_left"] == 0
    res = resume(ctx, "V6", revise(res, "dos"))
    assert res["status"] == "rejected" and "se agotaron" in res["values"]["detail"]


def test_v07_full_critical_revised_continues(ctx_factory):
    ctx = ctx_factory({"planner": planner_seq(plan(risk="high"), plan()), "implementer": writer()})
    ctx.db.create_task("V7", "demo", "t", "req", "full")
    res = start(ctx, "V7")
    assert res["gate"]["critical"] == ["plan de riesgo alto"]
    res = resume(ctx, "V7", revise(res, "hazlo en pasos pequeños, sin riesgo"))
    assert res["status"] == "done"
    assert open_backlog(ctx) == []  # el crítico del plan anterior quedó resuelto


# ---------------------------------------------------------------- edit

def test_e01_edit_returns_to_gate_with_new_hash(ctx_factory):
    ctx = ctx_factory({"planner": plan()})
    ctx.db.create_task("E1", "demo", "t", "req", "supervised")
    first = start(ctx, "E1")
    res = resume(ctx, "E1", edit(first, plan(summary="editado", steps=["paso editado"])))
    assert res["gate"]["gate"] == "PLAN" and res["gate"]["plan"]["summary"] == "editado"
    assert res["gate"]["plan_by"] == "editado por persona" and res["gate"]["hash"] != first["gate"]["hash"]
    assert roles(ctx) == ["explorer", "planner"]  # editar no vuelve a llamar al planificador


def test_e02_edited_plan_is_what_gets_implemented(ctx_factory, repo):
    ctx = ctx_factory({"planner": plan(summary="original"), "implementer": writer()})
    ctx.db.create_task("E2", "demo", "t", "req", "supervised")
    res = resume(ctx, "E2", edit(start(ctx, "E2"), plan(summary="EDITADO", steps=["solo esto"])))
    res = resume(ctx, "E2", approve(res))
    impl = [c for c in ctx.runner.calls if c.role == "implementer"][0]
    assert "EDITADO" in impl.prompt and "solo esto" in impl.prompt and "original" not in impl.prompt
    assert resume(ctx, "E2", approve(res))["status"] == "done"


@pytest.mark.parametrize("bad, msg", [
    ({**plan(), "steps": []}, "steps"),
    ({**plan(), "risk": "extreme"}, "risk"),
    ({**plan(), "files": ["C:/Windows/x.py"]}, "ruta inválida"),
    ({**plan(), "files": ["../fuera.py"]}, "ruta inválida"),
    ({**plan(), "extra": 1}, "campos desconocidos"),
    ({**plan(), "summary": ""}, "summary"),
    ("no soy un plan", "objeto JSON"),
])
def test_e03_invalid_edits_are_refused(ctx_factory, bad, msg):
    ctx = ctx_factory({"planner": plan()})
    ctx.db.create_task("E3", "demo", "t", "req", "supervised")
    res = start(ctx, "E3")
    with pytest.raises(OrqError, match=msg):
        resume(ctx, "E3", edit(res, bad))
    row = ctx.db.task("E3")
    assert row["status"] == "waiting_gate" and json.loads(row["pending_gate"])["hash"] == res["gate"]["hash"]


def test_e04_edit_adding_secret_path_warns(ctx_factory):
    ctx = ctx_factory({"planner": plan()})
    ctx.db.create_task("E4", "demo", "t", "req", "supervised")
    res = resume(ctx, "E4", edit(start(ctx, "E4"), plan(files=["nuevo.py", ".env"])))
    assert res["gate"]["warnings"] == ["el plan toca una ruta secreta: .env"]


def test_e05_full_edit_removes_critical(ctx_factory):
    ctx = ctx_factory({"planner": plan(files=["poetry.lock"]), "implementer": writer()})
    ctx.db.create_task("E5", "demo", "t", "req", "full")
    res = start(ctx, "E5")
    assert res["gate"]["critical"] == ["el plan toca una ruta protegida: poetry.lock"]
    res = resume(ctx, "E5", edit(res, plan(files=["nuevo.py"])))
    assert res["status"] == "done" and open_backlog(ctx) == []


def test_e06_full_edit_adding_protected_stops_again(ctx_factory):
    ctx = ctx_factory({"planner": plan(risk="high")})
    ctx.db.create_task("E6", "demo", "t", "req", "full")
    res = resume(ctx, "E6", edit(start(ctx, "E6"), plan(files=["poetry.lock"])))
    assert res["status"] == "waiting_gate"
    assert res["gate"]["critical"] == ["el plan toca una ruta protegida: poetry.lock"]
    assert open_backlog(ctx) == [("critical", "el plan toca una ruta protegida: poetry.lock")]


def _fake_cli_profile(ctx_factory):
    ctx = ctx_factory({})
    ctx.profile.models.runner = "fake"
    save(ctx.profile)
    return ctx


def test_e07_cli_edit_roundtrip(ctx_factory, tmp_path, capsys):
    ctx = _fake_cli_profile(ctx_factory)
    assert main(["task", "new", "--project", "demo", "--mode", "supervised", "--id", "CLI1", "--title", "t",
                 "--requirement", "r"]) == 0
    assert main(["run", "CLI1"]) == 0
    out = tmp_path / "plan.json"
    assert main(["gate", "show", "CLI1", "--json", "--out", str(out)]) == 0
    edited = json.loads(out.read_text(encoding="utf-8"))
    edited["summary"] = "editado por CLI"
    out.write_text(json.dumps(edited, ensure_ascii=False), encoding="utf-16")  # como `>` de PowerShell 5
    h = json.loads(ctx.db.task("CLI1")["pending_gate"])["hash"][:8]
    assert main(["gate", "edit", "CLI1", h, "--plan-file", str(out)]) == 0
    gate = json.loads(ctx.db.task("CLI1")["pending_gate"])
    assert gate["gate"] == "PLAN" and gate["plan"]["summary"] == "editado por CLI" and gate["hash"][:8] != h
    capsys.readouterr()
    assert main(["gate", "show", "CLI1", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["summary"] == "editado por CLI"  # stdout es solo el JSON
    assert main(["gate", "revise", "CLI1", gate["hash"][:8], "--feedback", "otra vuelta"]) == 0
    assert json.loads(ctx.db.task("CLI1")["pending_gate"])["round"] == 2


# ---------------------------------------------------------------- plan del chat

def test_c01_chat_plan_supervised(ctx_factory, repo):
    ctx = ctx_factory({"implementer": writer()})
    ctx.db.create_task("C1", "demo", "t", "req", "supervised", plan=plan(summary="pensado en el chat"))
    res = start(ctx, "C1")
    assert res["gate"]["plan_by"] == "chat" and res["gate"]["plan"]["summary"] == "pensado en el chat"
    res = resume(ctx, "C1", approve(res))
    assert resume(ctx, "C1", approve(res))["status"] == "done"
    assert roles(ctx) == ["implementer", "reviewer", "security"]  # nunca se llamó al planificador


def test_c02_chat_plan_cannot_skip_critical(ctx_factory):
    ctx = ctx_factory({})
    ctx.db.create_task("C2", "demo", "t", "req", "full", plan=plan(files=["poetry.lock"]))
    res = start(ctx, "C2")
    assert res["status"] == "waiting_gate" and res["gate"]["critical"]
    assert roles(ctx) == ["po"]  # el plan del chat no llama al planificador; el crítico sí pasa por el PO


def test_c03_chat_plan_verify(ctx_factory, repo):
    ctx = ctx_factory({})
    ctx.db.create_task("C3", "demo", "t", "req", "verify", plan=plan())
    res = start(ctx, "C3")
    assert res["status"] == "done" and roles(ctx) == [] and not (repo / "nuevo.py").exists()


def test_c04_invalid_chat_plan_is_refused(ctx_factory, tmp_path):
    _fake_cli_profile(ctx_factory)
    bad = tmp_path / "plan.json"
    bad.write_text(json.dumps({**plan(), "risk": "x"}), encoding="utf-8")
    assert main(["task", "new", "--project", "demo", "--id", "C4", "--title", "t", "--requirement", "r",
                 "--plan-file", str(bad)]) == 1
    assert Db().task("C4", required=False) is None


def test_c05_chat_followups_default_to_backlog(ctx_factory):
    ctx = ctx_factory({"implementer": writer()})
    chat_plan = {**plan(), "followups": [{"title": "Documentar la API"}]}
    ctx.db.create_task("C5", "demo", "t", "req", "full", plan=chat_plan)
    res = start(ctx, "C5")
    assert res["status"] == "done" and res["values"]["spawned"] == []
    assert ("followup", "Documentar la API") in open_backlog(ctx)


# ---------------------------------------------------------------- persistencia

def test_p01_db_migration_adds_plan_column(orq_home):
    orq_home.mkdir(parents=True, exist_ok=True)
    old = sqlite3.connect(paths.domain_db())
    old.executescript("""
        CREATE TABLE projects (slug TEXT PRIMARY KEY, name TEXT NOT NULL, root TEXT NOT NULL,
            profile_path TEXT NOT NULL, created_at TEXT NOT NULL, updated_at TEXT NOT NULL);
        CREATE TABLE tasks (id TEXT PRIMARY KEY, project TEXT NOT NULL REFERENCES projects(slug), title TEXT NOT NULL,
            requirement TEXT NOT NULL, mode TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'pending',
            detail TEXT NOT NULL DEFAULT '', pending_gate TEXT, parent TEXT, jira_key TEXT,
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL);
        INSERT INTO projects VALUES ('demo', 'demo', '.', 'x', 't', 't');
        INSERT INTO tasks(id, project, title, requirement, mode, created_at, updated_at)
            VALUES ('VIEJA', 'demo', 't', 'r', 'verify', 't', 't');
    """)
    old.commit()
    old.close()
    db = Db()
    try:
        assert db.task("VIEJA")["plan"] is None and db.task("VIEJA")["cost_usd"] == 0
        db.create_task("NUEVA", "demo", "t", "r", "verify", plan=plan())
        assert json.loads(db.task("NUEVA")["plan"])["summary"] == "s"
    finally:
        db.close()

"""ADR 0026: los ADR del proyecto viven en los repos del proyecto."""
import pytest
from conftest import git, make_profile, plan, writer

from orquestador.adr import ProjectAdrs, parse, primary_location, set_status_text
from orquestador.db import Db
from orquestador.graph import resume, start
from orquestador.profile import Adrs, Component, Workspace

ADR = "docs/adr/0001-usar-redis.md"


@pytest.mark.parametrize("line, status", [
    ("- Estado: aceptado", "aceptado"),
    ("Estado: propuesto", "propuesto"),
    ("Estado: propuesto (acepta y completa el ADR 0026)", "propuesto"),
    ("Estado: propuesto · Fecha: 2026-12-19", "propuesto"),
    ("**Estado**: aceptado", "aceptado"),
])
def test_parser_reads_and_rewrites_hand_written_status_lines(line, status):
    text = f"# Título\n\n{line}\n\n## Contexto\n\nc\n"
    assert parse(text) == ("Título", status, None)
    changed = set_status_text(text, "rechazado")
    assert changed == text.replace(line, line.replace(status, "rechazado"))
    assert parse(changed)[1] == "rechazado"


@pytest.mark.parametrize("heading", ["# 0043. ADR 0043: Título", "# ADR 0043 · Título", "# Título"])
def test_parser_reads_title_and_supersedes(heading):
    assert parse(f"{heading}\n\n- Estado: propuesto\n- Sustituye a: 0004\n") == ("Título", "propuesto", 4)


def _commit_adr(root, name: str) -> None:
    (root / "docs" / "adr").mkdir(parents=True, exist_ok=True)
    (root / "docs" / "adr" / name).write_text(f"# {name[:-3]}\n\n- Estado: aceptado\n", encoding="utf-8")
    git(root, "add", "-A")
    git(root, "commit", "-q", "-m", name)


def test_numbers_are_reserved_across_tasks(repo):
    _commit_adr(repo, "0001-x.md")
    adrs = ProjectAdrs(make_profile(repo))
    db = Db()
    try:
        assert db.reserve_adr_number("demo", "T1", floor=5) == 6
        assert db.reserve_adr_number("demo", "T2", floor=5) == 7
        assert adrs.next_number(db, "T3") == 8
    finally:
        db.close()


def test_project_adrs_are_the_union_of_every_repo(tmp_path):
    root = tmp_path / "multi"
    for comp, name in (("backend", "0003-x.md"), ("frontend", "0007-y.md")):
        (root / comp).mkdir(parents=True)
        git(root / comp, "init", "-q", "-b", "main")
        _commit_adr(root / comp, name)
    profile = make_profile(root, workspace=Workspace(isolation="multi_repo", base_branch="main"),
                           components=[Component(name="backend", path="backend", repo=True),
                                       Component(name="frontend", path="frontend", repo=True)])
    adrs = ProjectAdrs(profile)
    assert [(a.number, a.component) for a in adrs.list()] == [(3, "backend"), (7, "frontend")]
    assert adrs.max_number() == 7
    assert "(backend)" in adrs.summary() and "(frontend)" in adrs.summary()
    assert primary_location(profile).name == "backend"
    assert primary_location(profile.model_copy(update={"adr": Adrs(primary="frontend")})).name == "frontend"

    (root / "backend" / "docs" / "adr" / "0009-z.md").write_text("# Z\n\n- Estado: propuesto\n", encoding="utf-8")
    assert [a.number for a in adrs.list()] == [3, 7]
    assert [a.number for a in adrs.list(from_worktree=True)] == [3, 7, 9]


def _adr_task(ctx_factory, **kw):
    ctx = ctx_factory({"planner": plan(adr={"needed": True, "title": "Usar Redis", "context": "c", "decision": "d"}),
                       "implementer": writer()}, **kw)
    ctx.db.create_task("R1", "demo", "Cache", "req", "supervised")
    res = start(ctx, "R1")
    res = resume(ctx, "R1", {"decision": "approve", "hash": res["gate"]["hash"][:8], "by": "persona"})
    return ctx, res


def test_supervised_adr_travels_with_the_task_branch_and_is_accepted(ctx_factory, repo):
    ctx, res = _adr_task(ctx_factory)
    assert res["gate"]["gate"] == "CIERRE"
    assert res["gate"]["adrs"] == [ADR]
    assert ADR in res["gate"]["changed"]
    res = resume(ctx, "R1", {"decision": "approve", "hash": res["gate"]["hash"][:8], "by": "persona",
                             "accept_adr": [ADR]})
    assert res["status"] == "done" and res["values"]["adr"] == ADR
    assert "- Estado: aceptado" in git(repo, "show", f"orq/R1:{ADR}")
    assert not (repo / ADR).exists()  # el checkout del usuario no se toca


def test_orchestrator_adr_is_not_a_permission_violation(ctx_factory):
    _, res = _adr_task(ctx_factory, write_paths=["*.py"])
    assert res["gate"]["gate"] == "CIERRE"
    assert ADR in res["gate"]["changed"]

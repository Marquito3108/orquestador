"""Integración del checkpoint: una pausa no vuelve a ejecutar escritores."""
from pathlib import Path

import pytest
from conftest import git, plan, writer

from orquestador import capture_flow, design
from orquestador.errors import OrqError
from orquestador.graph import resume, start
from orquestador.profile import Commands, Component, Design, Workspace


@pytest.fixture
def flow(ctx_factory, repo, tmp_path, monkeypatch):
    profile_comp = Component(name="web", path=".", kind="frontend",
                             commands=Commands(e2e="synthetic e2e", capture="synthetic capture"))
    ref = design.Reference(tmp_path, "v1", "abc", {"SCR-1": design.Screen("SCR-1", images=["ref.png"])})
    screens = [{"id": "SCR-1", "route": "/list", "state": "lista", "widths": [360], "axe": False}]
    app_plan = plan(files=["app.py"], screens=screens)
    ctx = ctx_factory({"planner": app_plan, "implementer": writer("app.py"), "visual": {
        "approved": True, "summary": "coincide", "findings": [], "by_spec": [], "pending": [],
        "reviewed": ["SCR-1-360.png"],
    }}, components=[profile_comp], workspace=Workspace(isolation="worktree", base_branch="main", merge_on_close=True))
    ctx.profile.design = Design(source="prototipo", ref="v1", paths=["entrega"], screen_pattern=r"SCR-\d+",
                                preflight_screen="SCR-1")
    monkeypatch.setattr(design, "load", lambda p: ref)
    monkeypatch.setattr(capture_flow, "preflight", lambda p, r: {".": git(repo, "rev-parse", "HEAD").strip()})
    from orquestador import workspace
    controls = {"capture_fails": True, "check_code": 0, "skipped": False, "check_calls": 0}

    def run_checks(*args):
        controls["check_calls"] += 1
        return [{"component": "web", "kind": "e2e", "cmd": "synthetic e2e", "ok": not controls["check_code"],
                 "code": controls["check_code"], "tail": "", "skipped": controls["skipped"], "executed": True}]

    def capture(p, workdir, current_plan, changed, out):
        if controls["capture_fails"]:
            raise OrqError("servidor del checkout no está listo")
        pic = out / "SCR-1-360.png"
        pic.write_bytes((workdir / "app.py").read_bytes())
        return {"SCR-1": [pic.as_posix()]}

    monkeypatch.setattr(workspace, "run_checks", run_checks)
    monkeypatch.setattr(capture_flow, "capture_task", capture)
    return ctx, controls


def _start(flow, mode="full"):
    ctx, _ = flow
    ctx.db.create_task("D-CAP", "demo", "t", "ajusta SCR-1", mode)
    result = start(ctx, "D-CAP")
    return result if mode == "full" else _approve(ctx, result)


def _approve(ctx, result):
    return resume(ctx, "D-CAP", {"decision": "approve", "hash": result["gate"]["hash"], "by": "persona"})


@pytest.mark.parametrize("changed", [False, True])
def test_capture_resumes_same_branch_and_revalidates_only_if_diff_changed(flow, changed):
    ctx, controls = flow
    with pytest.raises(OrqError, match="capture: servidor del checkout"):
        _start(flow)
    assert ctx.db.task("D-CAP")["status"] == "failed"
    assert not any(c.role in ("reviewer", "visual") for c in ctx.runner.calls)
    cwd = next(c.cwd for c in ctx.runner.calls if c.role == "implementer")
    assert git(cwd, "branch", "--show-current").strip() == "orq/D-CAP"
    if changed:
        (cwd / "app.py").write_text("x = 2\n", encoding="utf-8")
    controls["capture_fails"] = False
    assert start(ctx, "D-CAP")["status"] == "done"
    roles = [c.role for c in ctx.runner.calls]
    assert roles.count("implementer") == 1
    assert controls["check_calls"] == 1 + changed
    assert roles.count("reviewer") == 1
    assert roles.count("visual") == 1


def test_missing_or_changed_capture_at_close_requires_new_approval(flow):
    ctx, controls = flow
    controls["capture_fails"] = False
    close = _start(flow, "supervised")
    assert close["gate"]["gate"] == "CIERRE"
    pic = Path(close["values"]["visual"]["compared"][0]["built"][0])
    pic.unlink()
    refreshed = _approve(ctx, close)
    assert refreshed["gate"]["gate"] == "CIERRE"
    assert refreshed["gate"]["hash"] != close["gate"]["hash"]
    assert [c.role for c in ctx.runner.calls].count("implementer") == 1
    assert _approve(ctx, refreshed)["status"] == "done"


def test_skipped_e2e_never_auto_merges(flow):
    ctx, controls = flow
    controls.update(capture_fails=False, skipped=True)
    close = _start(flow)
    assert close["gate"]["gate"] == "CIERRE"
    assert "E2E" in close["gate"]["reason"]
    assert "hola" in git(ctx.profile.root_path, "show", "main:app.py")


def test_unconfirmed_test_failure_resumes_checks_without_new_writers(flow, monkeypatch):
    from orquestador import test_diagnosis

    ctx, controls = flow
    controls.update(check_code=1, capture_fails=False)
    monkeypatch.setattr(test_diagnosis, "diagnose_test_failures",
                        lambda *args: [{"status": "pause", "file": "tests/e2e/app.spec.ts", "line": 7,
                                        "assertion": "expect(...)", "reason": "no se reprodujo"}])
    with pytest.raises(OrqError, match="diagnóstico de pruebas"):
        _start(flow)
    assert not any(c.role in ("visual", "reviewer") for c in ctx.runner.calls)
    assert ctx.db.task("D-CAP")["status"] == "failed"
    controls["check_code"] = 0
    assert start(ctx, "D-CAP")["status"] == "done"
    assert [c.role for c in ctx.runner.calls].count("implementer") == 1


def test_preflight_failure_pauses_screen_task_before_isolation(flow, monkeypatch):
    ctx, controls = flow
    controls["capture_fails"] = False
    passing = capture_flow.preflight

    def broken(*args):
        raise OrqError("capture no está en la base")

    monkeypatch.setattr(capture_flow, "preflight", broken)
    with pytest.raises(OrqError, match="preflight: capture no está"):
        _start(flow)
    assert "implementer" not in [c.role for c in ctx.runner.calls]
    assert ctx.db.task("D-CAP")["status"] == "failed"
    monkeypatch.setattr(capture_flow, "preflight", passing)
    assert start(ctx, "D-CAP")["status"] == "done"
    assert [c.role for c in ctx.runner.calls].count("planner") == 1

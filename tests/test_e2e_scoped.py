"""La e2e corre solo las specs de la tarea y su timeout es un fallo de entorno (ADR 0045)."""
from __future__ import annotations

import sys
from pathlib import Path

import pytest
from conftest import make_profile, plan, writer

from orquestador import workspace as ws
from orquestador.errors import OrqError
from orquestador.graph import start
from orquestador.profile import Commands, Component

PY = f'"{sys.executable}"'


def _echo(tmp_path: Path) -> str:
    f = tmp_path / "echo.py"
    f.write_text("import sys\nprint('ARGS=' + '|'.join(sys.argv[1:]))\nprint('1 passed')\n", encoding="utf-8")
    return f'{PY} "{f}"'


def _project(tmp_path: Path, e2e: str):
    root = tmp_path / "proj"
    for rel in ("web/e2e/a.spec.ts", "web/e2e/helpers/login.ts", "web/src/x.ts", "web/src/x.spec.ts",
                "api/e2e/b.spec.ts"):
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text("//\n", encoding="utf-8")
    comps = [Component(name="web", path="web", kind="frontend", commands=Commands(e2e=e2e)),
             Component(name="api", path="api", kind="backend")]
    return root, make_profile(root, components=comps)


def _e2e(results: list[dict]) -> list[dict]:
    return [r for r in results if r["kind"] == "e2e"]


def test_e2e_runs_only_the_specs_the_task_changed(tmp_path):
    root, p = _project(tmp_path, _echo(tmp_path) + " {specs}")
    changed = ["web/e2e/a.spec.ts", "web/e2e/helpers/login.ts", "web/src/x.ts", "web/src/x.spec.ts",
               "api/e2e/b.spec.ts", "web/e2e/borrada.spec.ts"]
    (res,) = _e2e(ws.run_checks(p, root, ("e2e",), changed))
    assert res["ok"] and res["executed"]
    assert "ARGS=e2e/a.spec.ts\n" in res["tail"].replace("\r", "")
    assert res["cmd"].endswith('"e2e/a.spec.ts"')
    assert res["specs"] == ["e2e/a.spec.ts"]


def test_e2e_with_marker_and_no_specs_is_not_run(tmp_path):
    root, p = _project(tmp_path, _echo(tmp_path) + " {specs}")
    assert _e2e(ws.run_checks(p, root, ("e2e",), ["web/src/x.ts"])) == []
    assert _e2e(ws.run_checks(p, root, ("e2e",))) == []


def test_e2e_without_marker_runs_the_command_as_is(tmp_path):
    root, p = _project(tmp_path, _echo(tmp_path))
    (res,) = _e2e(ws.run_checks(p, root, ("e2e",), ["web/e2e/a.spec.ts"]))
    assert res["ok"] and "ARGS=\n" in res["tail"].replace("\r", "")


def test_a_spec_name_that_could_break_the_command_stops_the_checks(tmp_path):
    root, p = _project(tmp_path, _echo(tmp_path) + " {specs}")
    bad = "web/e2e/a&b.spec.ts"
    (root / bad).write_text("//\n", encoding="utf-8")
    with pytest.raises(OrqError, match="nombre de spec"):
        ws.run_checks(p, root, ("e2e",), [bad])


def test_e2e_timeout_explains_it_is_not_the_code(tmp_path):
    hang = tmp_path / "hang.py"
    hang.write_text("import time\ntime.sleep(30)\n", encoding="utf-8")
    ok, code, out = ws._run(f'{PY} "{hang}"', tmp_path, 2, "e2e")
    assert not ok and code == -1
    assert "no terminó en el tope" in out and "no terminó sola" not in out


def test_e2e_timeout_pauses_the_task_without_spending_a_lap(ctx_factory, tmp_path):
    flag = tmp_path / "rapida.txt"
    e2e = tmp_path / "e2e.py"
    e2e.write_text(f"import pathlib, time\nif not pathlib.Path(r'{flag}').exists():\n    time.sleep(30)\n"
                   "print('1 passed')\n", encoding="utf-8")
    comps = [Component(name="web", path=".", kind="frontend", commands=Commands(e2e=f'{PY} "{e2e}"'))]
    ctx = ctx_factory({"planner": plan(files=["app.py"]), "implementer": writer("app.py", "v = 1\n")}, components=comps)
    ctx.profile.gates.command_timeout_s = 2
    ctx.db.create_task("T45", "demo", "E2E que no cabe en el tope", "req", "full")
    with pytest.raises(OrqError, match=r"(?s)checks:.*timeout \(2s\)"):
        start(ctx, "T45")
    assert ctx.db.task("T45")["status"] == "failed"
    assert [c.role for c in ctx.runner.calls].count("implementer") == 1
    flag.write_text("ok", encoding="utf-8")
    ctx.profile.gates.command_timeout_s = 60
    assert start(ctx, "T45")["status"] == "done"
    assert [c.role for c in ctx.runner.calls].count("implementer") == 1

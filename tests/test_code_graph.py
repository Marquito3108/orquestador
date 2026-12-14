"""ADR 0018: mapa Graphify bajo ORQ_HOME, instalable desde init, contexto al explorador."""
from pathlib import Path

import pytest
from rich.console import Console

from orquestador import code_graph, paths
from orquestador.graph import start
from orquestador.init import DefaultsAsker, run_init
from orquestador.profile import CodeGraph, ProjectProfile, save


def test_ignore_lines_exclude_tests_and_extras():
    lines = code_graph.ignore_lines(CodeGraph(enabled=True, exclude_tests=True, ignore=["kit-visual/", "docs/raw/"]))
    assert "**/node_modules/" in lines
    assert "**/*.spec.ts" in lines
    assert "kit-visual/" in lines
    assert code_graph.ignore_lines(CodeGraph(exclude_tests=False)).count("**/*.spec.ts") == 0


def test_temporary_ignore_does_not_leave_files(repo):
    target = repo / ".graphifyignore"
    assert not target.exists()
    with code_graph._temporary_ignore(repo, ["**/dist/", "**/e2e/"]):
        assert target.is_file()
        assert "**/dist/" in target.read_text(encoding="utf-8")
    assert not target.exists()


def test_temporary_ignore_restores_existing(repo):
    target = repo / ".graphifyignore"
    target.write_text("mine/\n", encoding="utf-8")
    with code_graph._temporary_ignore(repo, ["**/dist/"]):
        text = target.read_text(encoding="utf-8")
        assert "mine/" in text and "**/dist/" in text
    assert target.read_text(encoding="utf-8") == "mine/\n"


def test_init_enables_code_graph_by_default_for_code_projects(repo, monkeypatch):
    calls = []

    def fake_sync(profile, force=False):
        calls.append((profile.slug, force, profile.code_graph.enabled))
        return {"nodes": 3, "edges": 5, "path": "x", "skipped": False, "cached": False}

    monkeypatch.setattr("orquestador.code_graph.ensure_tool", lambda: Path("python"))
    monkeypatch.setattr("orquestador.code_graph.sync", fake_sync)
    monkeypatch.setattr("orquestador.init.code_graph.ensure_tool", lambda: Path("python"))
    monkeypatch.setattr("orquestador.init.code_graph.sync", fake_sync)
    (repo / "pyproject.toml").write_text('[project]\nname = "demo"\ndependencies = ["fastapi"]\n', encoding="utf-8")
    profile = run_init(repo, DefaultsAsker({"Motor de agentes": "fake"}), Console(quiet=True))
    assert profile.code_graph.enabled is True
    assert profile.code_graph.exclude_tests is True
    assert calls and calls[0][2] is True and calls[0][1] is True


def test_init_can_skip_code_graph(repo, monkeypatch):
    monkeypatch.setattr("orquestador.init.code_graph.ensure_tool", lambda: (_ for _ in ()).throw(AssertionError("no")))
    ask = DefaultsAsker({
        "Motor de agentes": "fake",
        "¿Instalar Graphify y construir el mapa de código para este proyecto?": False,
    })
    profile = run_init(repo, ask, Console(quiet=True))
    assert profile.code_graph.enabled is False


def test_attach_noop_when_disabled(ctx_factory, repo):
    ctx = ctx_factory()
    assert ctx.profile.code_graph.enabled is False
    prompt = "hola"
    assert code_graph.attach(ctx.profile, "req", prompt) == prompt


def test_explorer_receives_code_graph_when_enabled(ctx_factory, repo, monkeypatch):
    def fake_attach(profile, requirement, prompt):
        return prompt + "\n\n## Mapa de código\nHUB: App"

    # El autouse stubea attach; lo reactivamos solo aquí.
    monkeypatch.setattr("orquestador.graph.code_graph.attach", fake_attach)
    ctx = ctx_factory()
    ctx.profile = ctx.profile.model_copy(update={"code_graph": CodeGraph(enabled=True)})
    save(ctx.profile)
    ctx.db.create_task("G1", "demo", "t", "revisar App", "verify")
    start(ctx, "G1")
    explorer = next(call for call in ctx.runner.calls if call.role == "explorer")
    assert "## Mapa de código" in explorer.prompt and "HUB: App" in explorer.prompt


def test_code_graph_dir_is_under_orq_home(orq_home):
    p = paths.code_graph_dir("demo")
    assert p == orq_home / "code-graph" / "demo"
    assert p.is_dir()

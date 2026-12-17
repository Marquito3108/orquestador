"""ADR 0018: mapa Graphify bajo ORQ_HOME, instalable desde init, contexto al explorador."""
import json
import subprocess
import sys
from pathlib import Path

import pytest
from rich.console import Console

from orquestador import code_graph, paths
from orquestador.graph import start
from orquestador.init import DefaultsAsker, run_init
from orquestador.profile import CodeGraph, ProjectProfile, save

# El fixture autouse sustituye code_graph.sync; estas pruebas restauran la función real.
_REAL_SYNC = code_graph.sync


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


def _write_graph(path: Path, payload) -> Path:
    path.write_text(json.dumps(payload), encoding="utf-8")
    return path


def test_stats_counts_graphify_links_as_edges(tmp_path):
    """Graphify 0.9 escribe aristas en `links`. Antes esto salía como 0 edges."""
    gj = _write_graph(tmp_path / "graph.json", {
        "directed": False,
        "multigraph": True,
        "graph": {"schema_version": 1, "graphify_version": "0.9.130"},
        "nodes": [{"id": "app"}, {"id": "db"}, {"id": "util"}],
        "links": [
            {"source": "app", "target": "db", "relation": "imports"},
            {"source": "app", "target": "util", "relation": "calls"},
        ],
        "hyperedges": [],
    })
    assert code_graph._stats(gj) == {"nodes": 3, "edges": 2}


def test_stats_counts_edges_key_without_double_counting_links(tmp_path):
    gj = _write_graph(tmp_path / "graph.json", {
        "nodes": [{"id": "a"}, {"id": "b"}],
        "edges": [{"source": "a", "target": "b", "relation": "calls"}],
        "links": [
            {"source": "a", "target": "b"},
            {"source": "b", "target": "a"},
        ],
    })
    assert code_graph._stats(gj) == {"nodes": 2, "edges": 1}


def test_stats_empty_edges_falls_back_to_links(tmp_path):
    gj = _write_graph(tmp_path / "graph.json", {
        "nodes": {"a": {"id": "a"}, "b": {"id": "b"}},
        "edges": [],
        "links": {"e1": {"source": "a", "target": "b", "relation": "imports"}},
    })
    assert code_graph._stats(gj) == {"nodes": 2, "edges": 1}


def test_stats_nodes_only_and_corrupt_file(tmp_path):
    only_nodes = _write_graph(tmp_path / "nodes.json", {"nodes": [{"id": "a"}]})
    assert code_graph._stats(only_nodes) == {"nodes": 1, "edges": 0}
    broken = tmp_path / "broken.json"
    broken.write_text("{", encoding="utf-8")
    assert code_graph._stats(broken) == {"nodes": 0, "edges": 0}
    assert code_graph._stats(tmp_path / "missing.json") == {"nodes": 0, "edges": 0}


def test_sync_and_prompt_report_links(repo, ctx_factory, monkeypatch):
    monkeypatch.setattr(code_graph, "sync", _REAL_SYNC)
    monkeypatch.setattr(code_graph, "ensure_tool", lambda: Path("python"))

    def fake_run(py, args, cwd=None):
        if args and args[0] == "extract":
            out = Path(args[args.index("--out") + 1])
            gj = out / "graphify-out" / "graph.json"
            gj.parent.mkdir(parents=True, exist_ok=True)
            gj.write_text(json.dumps({
                "nodes": [{"id": "app", "label": "app"}, {"id": "db", "label": "db"}],
                "links": [{"source": "app", "target": "db", "relation": "calls"}],
            }), encoding="utf-8")
        if args and args[0] == "god-nodes":
            return subprocess.CompletedProcess(args, 0, stdout="app (1)\n", stderr="")
        if args and args[0] == "query":
            return subprocess.CompletedProcess(args, 0, stdout="app calls db\n", stderr="")
        return subprocess.CompletedProcess(args, 0, stdout="", stderr="")

    monkeypatch.setattr(code_graph, "_run", fake_run)
    ctx = ctx_factory()
    profile = ctx.profile.model_copy(update={"code_graph": CodeGraph(enabled=True)})
    info = code_graph.sync(profile, force=True)
    assert info["nodes"] == 2 and info["edges"] == 1 and info["cached"] is False
    cached = code_graph.sync(profile)
    assert cached["edges"] == 1 and cached["cached"] is True
    text = code_graph._format(profile, "revisar app")
    assert "2 nodos, 1 edges" in text
    assert "app calls db" in text


def test_run_decodes_graphify_output_as_utf8(tmp_path):
    # Graphify writes UTF-8; on Windows the locale codec (cp1252) cannot decode bytes like 0x8d,
    # the reader thread dies and stdout came back as None. Stray invalid bytes must not break it either.
    fake = tmp_path / "graphify"
    fake.mkdir()
    (fake / "__main__.py").write_text(
        "import sys\nsys.stdout.buffer.write('nodo č → '.encode('utf-8') + b'\\xff\\n')\n",
        encoding="utf-8")
    proc = code_graph._run(Path(sys.executable), ["query", "x"], cwd=tmp_path)
    assert proc.returncode == 0
    assert proc.stdout.startswith("nodo č → ")

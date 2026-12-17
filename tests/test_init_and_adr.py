import pytest
from rich.console import Console

from orquestador import paths
from orquestador.adr import AdrStore
from orquestador.errors import OrqError
from orquestador.init import DefaultsAsker, run_init
from orquestador.profile import load_slug


def test_init_with_defaults(repo):
    (repo / "pyproject.toml").write_text('[project]\nname = "demo"\ndependencies = ["fastapi"]\n', encoding="utf-8")
    profile = run_init(repo, DefaultsAsker({"Motor de agentes": "fake"}), Console(quiet=True))
    assert profile.name == "proyecto"
    assert profile.architecture == "monolito"
    assert "python" in profile.languages
    assert profile.permissions.modes == ["verify", "supervised", "full"]
    assert profile.workspace.isolation == "worktree" and profile.workspace.base_branch == "main"
    assert load_slug(profile.slug) == profile
    assert not (repo / ".orq").exists()  # el perfil vive en el orquestador, no en el proyecto


def test_init_drops_corpus_when_java_is_missing(repo, monkeypatch):
    monkeypatch.setattr("orquestador.init.lucene_index.java_ready", lambda: (False, "falta javac (JDK 21)"))
    (repo / "docs").mkdir()
    (repo / "docs" / "spec.md").write_text("hola\n", encoding="utf-8")
    profile = run_init(repo, DefaultsAsker({
        "Motor de agentes": "fake",
        "Documentos a indexar con Lucene": "docs",
    }), Console(quiet=True))
    assert profile.corpus == []


def test_init_prepares_lucene_when_the_jdk_is_present(repo, monkeypatch):
    monkeypatch.setattr("orquestador.init.lucene_index.java_ready", lambda: (True, "JDK listo"))
    seen = {}
    monkeypatch.setattr("orquestador.init.lucene_index.prepare", lambda: seen.setdefault("prepare", True))
    monkeypatch.setattr("orquestador.init.lucene_index.sync", lambda profile: seen.setdefault("docs", ["docs/spec.md"]))
    (repo / "docs").mkdir()
    (repo / "docs" / "spec.md").write_text("hola\n", encoding="utf-8")
    profile = run_init(repo, DefaultsAsker({
        "Nombre del proyecto": "Con indice",
        "Motor de agentes": "fake",
        "Documentos a indexar con Lucene": "docs",
    }), Console(quiet=True))
    assert profile.corpus == ["docs"] and seen == {"prepare": True, "docs": ["docs/spec.md"]}


def test_init_custom_answers_and_no_overwrite(repo):
    ask = DefaultsAsker({"Nombre del proyecto": "Mi App", "Arquitectura": "microservicios",
                         "Notas de arquitectura": "hexagonal + CQRS", "Perfil de permisos": "estricto"})
    p = run_init(repo, ask, Console(quiet=True))
    assert p.name == "Mi App" and p.slug == "mi-app" and p.architecture_notes == "hexagonal + CQRS"
    assert p.permissions.modes == ["verify", "supervised"]
    with pytest.raises(OrqError):
        run_init(repo, ask, Console(quiet=True))


def test_adr_stores_are_separate_and_immutable(orq_home):
    orch = AdrStore.orchestrator()
    proj = AdrStore.for_project("demo")
    a = orch.create("Usar LangGraph", "c", "d")
    b = proj.create("Usar Postgres", "c", "d")
    assert a.number == 1 and b.number == 1
    assert proj.dir == paths.home() / "adr" / "demo"
    c = proj.create("Usar SQLite", "c", "d", supersedes=1)
    assert [x.status for x in proj.list()] == ["sustituido", "propuesto"]
    assert c.number == 2
    with pytest.raises(OrqError):
        proj.set_status(9, "aceptado")

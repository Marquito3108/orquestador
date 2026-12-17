"""El init no trae nada de un proyecto concreto: propone según lo que detecta y pregunta solo lo que aplica."""
import json

from rich.console import Console

from orquestador.detect import detect
from orquestador.init import DefaultsAsker, run_init


def w(path, text=""):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def init(root, **answers):
    return run_init(root, DefaultsAsker({"Motor de agentes": "fake", **answers}), Console(quiet=True), force=True)


def test_g01_prefixes_come_from_the_declared_corpus(repo):
    w(repo / "docs" / "spec.md", "## SR-1\n## SR-2\n## SR-3\nCriterios: CA-1, CA-2, CA-3\nUTF-8 UTF-8 UTF-8")
    p = init(repo, **{"Documentos a indexar": "docs"})
    assert p.trace.prefixes == ["SR", "CA"] and p.trace.test_prefixes == ["CA"]


def test_g02_without_corpus_or_answer_nothing_is_traced(repo):
    p = init(repo)
    assert not p.trace.enabled and p.trace.pattern() is None
    p = init(repo, **{"Prefijos de ids de spec": "req, us", "¿Cuáles son criterios": "us, otro"})
    assert p.trace.prefixes == ["REQ", "US"] and p.trace.test_prefixes == ["US"]


def test_g03_web_project_gets_screen_questions(repo):
    w(repo / "package.json", json.dumps({"name": "web", "scripts": {"build": "vite build"},
                                         "dependencies": {"react": "18"}}))
    p = init(repo, **{"Idioma de los textos": "portugués"})
    assert p.quality.viewports == [360, 768, 1440] and p.quality.ui_language == "portugués"


def test_g04_cli_project_is_not_asked_about_screens(repo):
    w(repo / "pyproject.toml", '[project]\nname = "herramienta"\n[project.scripts]\nh = "h:main"\n')
    asked = []

    class Spy(DefaultsAsker):
        def text(self, question, default=""):
            asked.append(question)
            return super().text(question, default)
    p = run_init(repo, Spy({"Motor de agentes": "fake"}), Console(quiet=True), force=True)
    assert p.quality.viewports == [] and p.quality.ui_language == ""
    assert not any("pantalla" in q or "interfaz" in q for q in asked)


def test_g05_docker_compose_is_offered_as_setup(repo):
    w(repo / "package.json", json.dumps({"name": "api", "scripts": {"test": "jest"}, "dependencies": {"express": "4"}}))
    w(repo / "docker-compose.yml", "services: {}\n")
    p = init(repo, **{"Hay docker-compose.yml": True})
    assert p.components[0].commands.setup == "docker compose -f docker-compose.yml up -d --wait"
    assert init(repo).components[0].commands.setup is None  # por omisión no se levanta nada


def test_g06_e2e_from_config_and_audits_per_ecosystem(tmp_path):
    w(tmp_path / "web" / "package.json", json.dumps({"name": "web", "dependencies": {"vue": "3"}}))
    w(tmp_path / "web" / "pnpm-lock.yaml")
    w(tmp_path / "web" / "playwright.config.ts")
    w(tmp_path / "api" / "composer.json", '{"require": {"laravel/framework": "11"}}')
    comps = {c.name: c for c in detect(tmp_path).components}
    assert comps["web"].commands.e2e == "pnpm exec playwright test"
    assert comps["web"].commands.audit == "pnpm audit --prod --audit-level high"
    assert comps["api"].commands.audit == "composer audit --no-dev"

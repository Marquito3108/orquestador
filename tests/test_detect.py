import json

from orquestador.detect import detect


def w(path, text=""):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def test_empty_folder_is_new_project(tmp_path):
    det = detect(tmp_path)
    assert det.architecture == "nuevo"
    assert det.components == []


def test_microfrontends_with_federation(tmp_path):
    for name in ("shell", "mf-ventas"):
        w(tmp_path / name / "package.json", json.dumps({
            "name": name, "scripts": {"build": "ng build", "test": "ng test"},
            "dependencies": {"@angular/core": "17", "@angular-architects/module-federation": "17"},
            "devDependencies": {"typescript": "5"}}))
        w(tmp_path / name / "pnpm-lock.yaml")
    det = detect(tmp_path)
    assert det.architecture == "microfrontends"
    shell = next(c for c in det.components if c.name == "shell")
    assert shell.kind == "frontend" and shell.package_manager == "pnpm"
    assert shell.commands.build == "pnpm run build" and "typescript" in shell.languages


def test_microservices_mixed_languages(tmp_path):
    w(tmp_path / "pagos" / "go.mod", "module pagos\nrequire github.com/gin-gonic/gin v1\n")
    w(tmp_path / "usuarios" / "pyproject.toml", '[project]\nname = "usuarios"\ndependencies = ["fastapi"]\n')
    w(tmp_path / "usuarios" / "tests" / "test_x.py")
    det = detect(tmp_path)
    assert det.architecture == "microservicios"
    assert {"go", "python"} <= set(det.languages)
    usuarios = next(c for c in det.components if c.name == "usuarios")
    assert usuarios.commands.test == "python -m pytest"


def test_fullstack_and_spring(tmp_path):
    w(tmp_path / "api" / "build.gradle.kts", 'plugins { id("org.springframework.boot") }')
    w(tmp_path / "api" / "src" / "main" / "java" / "App.java", "class App {}")
    w(tmp_path / "web" / "package.json", json.dumps({"name": "web", "dependencies": {"react": "18"}}))
    det = detect(tmp_path)
    assert det.architecture == "fullstack"
    api = next(c for c in det.components if c.name == "api")
    assert "spring-boot" in api.frameworks and api.kind == "backend"


def test_cli_and_secrets(tmp_path):
    w(tmp_path / "Cargo.toml", '[package]\nname = "tool"\n[dependencies]\nclap = "4"\n')
    w(tmp_path / ".env", "TOKEN=x")
    w(tmp_path / "AGENTS.md", "# reglas")
    det = detect(tmp_path)
    assert det.architecture == "cli"
    assert ".env" in det.secret_hints and "AGENTS.md" in det.conventions


def test_multimodule_gradle_is_one_component(tmp_path):
    w(tmp_path / "settings.gradle", "include 'a', 'b'")
    w(tmp_path / "build.gradle", "")
    w(tmp_path / "a" / "build.gradle", "")
    w(tmp_path / "b" / "build.gradle", "")
    det = detect(tmp_path)
    assert len(det.components) == 1

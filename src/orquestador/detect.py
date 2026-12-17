"""Detección del proyecto para proponer valores en `orq init`. Solo LEE archivos; no ejecuta nada del proyecto."""
from __future__ import annotations

import json
import os
import re
import tomllib
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path

from .profile import Commands, Component

SKIP_DIRS = {".git", "node_modules", ".venv", "venv", "env", "__pycache__", "dist", "build", "target", "out", ".next",
             ".nuxt", ".angular", ".gradle", ".idea", ".vscode", "bin", "obj", "vendor", "coverage", ".turbo", ".nx",
             ".pytest_cache", ".mypy_cache", ".dart_tool", "Pods", ".terraform", ".orq-data", "site-packages"}
MAX_DEPTH = 4
MAX_FILES = 30_000

EXT_LANG = {
    ".py": "python", ".ts": "typescript", ".tsx": "typescript", ".js": "javascript", ".jsx": "javascript",
    ".mjs": "javascript", ".cjs": "javascript", ".java": "java", ".kt": "kotlin", ".go": "go",
    ".rs": "rust", ".cs": "csharp", ".fs": "fsharp", ".php": "php", ".rb": "ruby", ".swift": "swift", ".dart": "dart",
    ".c": "c", ".h": "c", ".cpp": "cpp", ".cc": "cpp", ".hpp": "cpp", ".scala": "scala", ".vue": "vue",
    ".svelte": "svelte", ".ex": "elixir", ".exs": "elixir", ".r": "r", ".lua": "lua", ".sh": "shell",
    ".ps1": "powershell", ".sql": "sql", ".tf": "terraform", ".ipynb": "python", ".m": "objective-c",
}
NODE_FRAMEWORKS = {
    "@angular/core": "angular", "react": "react", "next": "nextjs", "vue": "vue", "nuxt": "nuxt", "svelte": "svelte",
    "@sveltejs/kit": "sveltekit", "astro": "astro", "solid-js": "solid", "express": "express", "@nestjs/core": "nestjs",
    "fastify": "fastify", "koa": "koa", "hono": "hono", "electron": "electron", "react-native": "react-native",
    "expo": "expo", "@ionic/angular": "ionic", "vite": "vite", "@angular-architects/module-federation": "module-federation",
    "@angular-architects/native-federation": "module-federation", "@module-federation/enhanced": "module-federation",
    "single-spa": "single-spa", "@playwright/test": "playwright", "cypress": "cypress", "jest": "jest", "vitest": "vitest",
    "prisma": "prisma", "typeorm": "typeorm",
}
# Auditoría de dependencias de producción, solo altas y críticas (ADR 0020). Es consultiva por omisión.
NODE_AUDIT = {"npm": "npm audit --omit=dev --audit-level=high", "pnpm": "pnpm audit --prod --audit-level high",
              "yarn": "yarn audit --groups dependencies --level high"}
UI = {"angular", "react", "nextjs", "vue", "nuxt", "svelte", "sveltekit", "astro", "solid"}
SERVER_JS = {"express", "nestjs", "fastify", "koa", "hono"}
PY_FRAMEWORKS = {"django": "django", "fastapi": "fastapi", "flask": "flask", "streamlit": "streamlit", "typer": "typer",
                 "click": "click", "torch": "pytorch", "tensorflow": "tensorflow", "scikit-learn": "scikit-learn",
                 "pandas": "pandas", "langgraph": "langgraph", "celery": "celery"}
CONVENTION_FILES = ("AGENTS.md", "CLAUDE.md", "CONTRIBUTING.md", "ARCHITECTURE.md", "README.md", ".editorconfig",
                    ".cursorrules", ".github/copilot-instructions.md")
MONOREPO_MARKERS = ("pnpm-workspace.yaml", "nx.json", "turbo.json", "lerna.json", "go.work", "rush.json")
SECRET_DEFAULTS = [".env", ".env.*", "**/.env", "**/.env.*", "**/*.pem", "**/*.key", "**/*.p12", "**/*.pfx",
                   "**/*.jks", "**/id_rsa*", "**/secrets/**", "**/*.tfstate", "**/*.tfstate.*"]


@dataclass
class Detection:
    root: Path
    is_git: bool = False
    multi_repo: bool = False
    has_commits: bool = False
    branch: str | None = None
    remote: str | None = None
    languages: list[str] = field(default_factory=list)
    language_files: dict[str, int] = field(default_factory=dict)
    components: list[Component] = field(default_factory=list)
    architecture: str = "nuevo"
    reasons: list[str] = field(default_factory=list)
    conventions: list[str] = field(default_factory=list)
    infra: list[str] = field(default_factory=list)
    manifests: list[str] = field(default_factory=list)  # rel paths: candidatos a ruta protegida
    lockfiles: list[str] = field(default_factory=list)
    secret_hints: list[str] = field(default_factory=list)
    file_count: int = 0


def _read(p: Path, limit: int = 400_000) -> str:
    try:
        return p.read_text(encoding="utf-8", errors="ignore")[:limit]
    except OSError:
        return ""


def _rel(root: Path, p: Path) -> str:
    r = p.relative_to(root).as_posix()
    return r or "."


def _gw(name: str) -> str:
    return f"{name}.bat" if os.name == "nt" else f"./{name}"


def _walk(root: Path):
    """(dir, files) hasta MAX_DEPTH, saltando dependencias y salidas de build."""
    count = 0
    for cur, dirs, files in os.walk(root):
        depth = len(Path(cur).relative_to(root).parts)
        dirs[:] = sorted(d for d in dirs if d not in SKIP_DIRS and not (d.startswith(".") and d not in (".github",)))
        if depth >= MAX_DEPTH:
            dirs[:] = []
        count += len(files)
        yield Path(cur), files
        if count > MAX_FILES:
            return


# ---------------------------------------------------------------- detectores por ecosistema

def _node(d: Path, files: set[str], root: Path) -> Component | None:
    if "package.json" not in files:
        return None
    try:
        pkg = json.loads(_read(d / "package.json"))
    except json.JSONDecodeError:
        pkg = {}
    deps = {**pkg.get("dependencies", {}), **pkg.get("devDependencies", {}), **pkg.get("peerDependencies", {})}
    fw = sorted({v for k, v in NODE_FRAMEWORKS.items() if k in deps})
    pm = "npm"
    for up in [d, *d.parents]:
        if (up / "pnpm-lock.yaml").exists():
            pm = "pnpm"; break
        if (up / "yarn.lock").exists():
            pm = "yarn"; break
        if (up / "bun.lockb").exists() or (up / "bun.lock").exists():
            pm = "bun"; break
        if (up / "package-lock.json").exists() or up == root:
            break
    scripts = pkg.get("scripts", {})
    run = (lambda s: f"{pm} run {s}") if pm != "yarn" else (lambda s: f"yarn {s}")
    e2e = next((s for s in ("e2e", "test:e2e", "e2e:ci") if s in scripts), None)
    has_deps = bool(pkg.get("dependencies"))
    exec_ = {"npm": "npx", "pnpm": "pnpm exec", "yarn": "yarn", "bun": "bunx"}[pm]
    e2e_cmd = run(e2e) if e2e else (
        f"{exec_} playwright test" if any(f.startswith("playwright.config.") for f in files) else
        f"{exec_} cypress run" if any(f.startswith("cypress.config.") for f in files) else None)
    cmds = Commands(build=run("build") if "build" in scripts else None,
                    test=(f"{pm} test" if "test" in scripts and "no test specified" not in scripts["test"] else None),
                    lint=run("lint") if "lint" in scripts else None,
                    e2e=e2e_cmd,
                    audit=NODE_AUDIT.get(pm) if has_deps else None,
                    run=run("start") if "start" in scripts else (run("dev") if "dev" in scripts else None))
    ts = "typescript" in deps or "tsconfig.json" in files
    kind = ("movil" if {"react-native", "expo", "ionic"} & set(fw) else "escritorio" if "electron" in fw
            else "frontend" if UI & set(fw) else "backend" if SERVER_JS & set(fw)
            else "cli" if pkg.get("bin") else "libreria")
    return Component(name=pkg.get("name") or d.name, path=_rel(root, d), kind=kind,
                     languages=["typescript" if ts else "javascript"], frameworks=fw, package_manager=pm, commands=cmds)


def _python(d: Path, files: set[str], root: Path) -> Component | None:
    manifests = [f for f in ("pyproject.toml", "requirements.txt", "setup.py", "setup.cfg", "Pipfile") if f in files]
    if not manifests:
        return None
    text = "\n".join(_read(d / f) for f in manifests).lower()
    fw = sorted({v for k, v in PY_FRAMEWORKS.items() if re.search(rf"(^|[\"'\s,\[]){re.escape(k)}\b", text, re.M)})
    pm = "uv" if "uv.lock" in files else "poetry" if "poetry.lock" in files else "pip"
    prefix = {"uv": "uv run ", "poetry": "poetry run "}.get(pm, "python -m ")
    has_tests = "pytest" in text or (d / "tests").is_dir() or (d / "test").is_dir()
    name = d.name
    is_cli = False
    if "pyproject.toml" in files:
        try:
            data = tomllib.loads(_read(d / "pyproject.toml"))
            name = data.get("project", {}).get("name") or data.get("tool", {}).get("poetry", {}).get("name") or name
            is_cli = bool(data.get("project", {}).get("scripts"))
        except tomllib.TOMLDecodeError:
            pass
    kind = ("backend" if {"django", "fastapi", "flask"} & set(fw) else
            "datos" if {"pytorch", "tensorflow", "scikit-learn", "pandas"} & set(fw) else
            "cli" if is_cli or {"typer", "click"} & set(fw) else "libreria")
    cmds = Commands(test=f"{prefix}pytest" if has_tests else None,
                    lint=f"{prefix}ruff check ." if "ruff" in text else None,
                    audit=(("python -m pip_audit" if pm == "pip" else f"{prefix}pip-audit") if "pip-audit" in text
                           else None),
                    run="python manage.py runserver" if "django" in fw and "manage.py" in files else None)
    return Component(name=name, path=_rel(root, d), kind=kind, languages=["python"], frameworks=fw,
                     package_manager=pm, commands=cmds)


def _jvm(d: Path, files: set[str], root: Path) -> Component | None:
    gradle = [f for f in ("build.gradle", "build.gradle.kts", "settings.gradle", "settings.gradle.kts") if f in files]
    if gradle:
        text = "\n".join(_read(d / f) for f in gradle)
        gw = _gw("gradlew") if "gradlew" in files or "gradlew.bat" in files else "gradle"
        cmds = Commands(build=f"{gw} build -x test", test=f"{gw} test")
        pm = "gradle"
    elif "pom.xml" in files:
        text = _read(d / "pom.xml")
        mvn = _gw("mvnw") if "mvnw" in files or "mvnw.cmd" in files else "mvn"
        cmds = Commands(build=f"{mvn} -q -DskipTests package", test=f"{mvn} -q test")
        pm = "maven"
    else:
        return None
    fw = sorted({n for k, n in (("org.springframework.boot", "spring-boot"), ("io.quarkus", "quarkus"),
                                ("io.micronaut", "micronaut"), ("com.android", "android"), ("ktor", "ktor")) if k in text})
    langs = ["kotlin"] if "kotlin" in text.lower() else []
    langs = langs + ["java"] if (d / "src" / "main" / "java").is_dir() or not langs else langs
    kind = "movil" if "android" in fw else "backend" if fw else "libreria"
    return Component(name=d.name, path=_rel(root, d), kind=kind, languages=langs, frameworks=fw, package_manager=pm,
                     commands=cmds)


def _simple(d: Path, files: set[str], root: Path) -> Component | None:
    if "go.mod" in files:
        text = _read(d / "go.mod")
        fw = sorted({n for k, n in (("gin-gonic", "gin"), ("labstack/echo", "echo"), ("gofiber", "fiber"),
                                    ("spf13/cobra", "cobra")) if k in text})
        kind = "backend" if {"gin", "echo", "fiber"} & set(fw) else "cli" if "cobra" in fw else "libreria"
        return Component(name=d.name, path=_rel(root, d), kind=kind, languages=["go"], frameworks=fw, package_manager="go",
                         commands=Commands(build="go build ./...", test="go test ./...", lint="go vet ./..."))
    if "Cargo.toml" in files:
        text = _read(d / "Cargo.toml")
        fw = sorted({n for k, n in (("axum", "axum"), ("actix-web", "actix"), ("tokio", "tokio"), ("clap", "clap"),
                                    ("tauri", "tauri")) if re.search(rf"^{k}\s*=", text, re.M)})
        kind = "backend" if {"axum", "actix"} & set(fw) else "escritorio" if "tauri" in fw else "cli" if "clap" in fw else "libreria"
        return Component(name=d.name, path=_rel(root, d), kind=kind, languages=["rust"], frameworks=fw, package_manager="cargo",
                         commands=Commands(build="cargo build", test="cargo test", lint="cargo clippy"))
    sln = [f for f in files if f.endswith((".sln", ".csproj", ".fsproj"))]
    if sln:
        text = "\n".join(_read(d / f) for f in sln)
        fw = ["aspnetcore"] if "Microsoft.AspNetCore" in text or "Sdk.Web" in text else []
        return Component(name=d.name, path=_rel(root, d), kind="backend" if fw else "libreria",
                         languages=["fsharp" if any(f.endswith(".fsproj") for f in sln) else "csharp"], frameworks=fw,
                         package_manager="dotnet", commands=Commands(build="dotnet build", test="dotnet test"))
    if "composer.json" in files:
        text = _read(d / "composer.json")
        fw = sorted({n for k, n in (("laravel/framework", "laravel"), ("symfony/", "symfony")) if k in text})
        return Component(name=d.name, path=_rel(root, d), kind="backend" if fw else "libreria", languages=["php"],
                         frameworks=fw, package_manager="composer",
                         commands=Commands(test="vendor/bin/phpunit" if "phpunit" in text else None,
                                           audit="composer audit --no-dev"))
    if "Gemfile" in files:
        text = _read(d / "Gemfile")
        fw = ["rails"] if "rails" in text else []
        return Component(name=d.name, path=_rel(root, d), kind="backend" if fw else "libreria", languages=["ruby"],
                         frameworks=fw, package_manager="bundler",
                         commands=Commands(test="bundle exec rspec" if "rspec" in text else "bundle exec rake test",
                                           audit="bundle exec bundle-audit check --update" if "bundler-audit" in text
                                           else None))
    if "pubspec.yaml" in files:
        flutter = "flutter:" in _read(d / "pubspec.yaml")
        return Component(name=d.name, path=_rel(root, d), kind="movil" if flutter else "libreria", languages=["dart"],
                         frameworks=["flutter"] if flutter else [], package_manager="pub",
                         commands=Commands(build="flutter build" if flutter else None,
                                           test="flutter test" if flutter else "dart test"))
    if "Package.swift" in files:
        return Component(name=d.name, path=_rel(root, d), kind="libreria", languages=["swift"], package_manager="swiftpm",
                         commands=Commands(build="swift build", test="swift test"))
    if "CMakeLists.txt" in files:
        return Component(name=d.name, path=_rel(root, d), kind="libreria", languages=["cpp"], package_manager="cmake",
                         commands=Commands(build="cmake -S . -B build && cmake --build build", test="ctest --test-dir build"))
    if any(f.endswith(".tf") for f in files):
        return Component(name=d.name, path=_rel(root, d), kind="infra", languages=["terraform"], package_manager="terraform",
                         commands=Commands(build="terraform validate", lint="terraform fmt -check"))
    return None


DETECTORS = (_node, _python, _jvm, _simple)
LOCKFILES = ("package-lock.json", "pnpm-lock.yaml", "yarn.lock", "bun.lockb", "bun.lock", "poetry.lock", "uv.lock",
             "Pipfile.lock", "Cargo.lock", "go.sum", "composer.lock", "Gemfile.lock", "pubspec.lock")
MANIFESTS = ("package.json", "pyproject.toml", "requirements.txt", "setup.py", "build.gradle", "build.gradle.kts",
             "settings.gradle", "settings.gradle.kts", "pom.xml", "go.mod", "Cargo.toml", "composer.json", "Gemfile",
             "pubspec.yaml", "Package.swift", "CMakeLists.txt", "angular.json", "gradlew", "gradlew.bat", "mvnw")


def _merge(a: Component, b: Component) -> Component:
    """Dos ecosistemas en la misma carpeta (p. ej. Spring con un package.json de herramientas)."""
    main, extra = (a, b) if a.kind not in ("libreria", "otro") or b.kind in ("libreria", "otro") else (b, a)
    cmds = Commands(**{k: getattr(main.commands, k) or getattr(extra.commands, k) for k in ("build", "test", "lint", "run")})
    return main.model_copy(update={
        "languages": list(dict.fromkeys(main.languages + extra.languages)),
        "frameworks": list(dict.fromkeys(main.frameworks + extra.frameworks)), "commands": cmds})


def _git(root: Path, det: Detection) -> None:
    gitdir = root / ".git"
    if gitdir.is_file():  # worktree o submódulo: `gitdir: <ruta>`
        m = re.match(r"gitdir:\s*(.+)", _read(gitdir).strip())
        gitdir = (root / m.group(1)).resolve() if m else gitdir
    if not gitdir.exists():
        return
    det.is_git = True
    head = _read(gitdir / "HEAD").strip()
    if head.startswith("ref: refs/heads/"):
        det.branch = head.removeprefix("ref: refs/heads/")
    common = gitdir
    if (gitdir / "commondir").exists():
        common = (gitdir / _read(gitdir / "commondir").strip()).resolve()
    det.has_commits = bool(det.branch and ((common / "refs" / "heads" / det.branch).exists()
                                           or det.branch in _read(common / "packed-refs"))) or (len(head) == 40)
    remotes = re.findall(r'\[remote "([^"]+)"\]', _read(common / "config"))
    det.remote = "origin" if "origin" in remotes else (remotes[0] if remotes else None)


def detect(root: Path) -> Detection:
    root = root.resolve()
    det = Detection(root=root)
    _git(root, det)
    by_dir: dict[Path, Component] = {}
    absorbed: list[Path] = []  # raíces multi-módulo: sus submódulos son parte del mismo componente
    ext = Counter()
    for d, files in _walk(root):
        fs = set(files)
        det.file_count += len(files)
        for f in files:
            lang = EXT_LANG.get(Path(f).suffix.lower())
            if lang:
                ext[lang] += 1
            if f in LOCKFILES:
                det.lockfiles.append(_rel(root, d / f))
            if f in MANIFESTS:
                det.manifests.append(_rel(root, d / f))
            if f.startswith(".env") or f.endswith((".pem", ".key", ".jks", ".p12", ".pfx")):
                det.secret_hints.append(_rel(root, d / f))
            if f.startswith(("Dockerfile", "docker-compose", "compose.")) or f in ("Jenkinsfile", "Chart.yaml",
                                                                                   "serverless.yml", "amplify.yml"):
                det.infra.append(_rel(root, d / f))
        if d == root:
            for c in CONVENTION_FILES:
                if (root / c).is_file():
                    det.conventions.append(c)
            for m in MONOREPO_MARKERS:
                if m in fs:
                    det.reasons.append(f"marcador de monorepo: {m}")
        if d.name in (".github",) and (d / "workflows").is_dir():
            det.infra.append(_rel(root, d / "workflows"))
        if any(a in d.parents for a in absorbed):
            continue
        for fn in DETECTORS:
            comp = fn(d, fs, root)
            if comp:
                by_dir[d] = _merge(by_dir[d], comp) if d in by_dir else comp
        if fs & {"settings.gradle", "settings.gradle.kts"} or ("pom.xml" in fs and "<modules>" in _read(d / "pom.xml")) \
                or ("Cargo.toml" in fs and "[workspace]" in _read(d / "Cargo.toml")):
            absorbed.append(d)
    if absorbed:
        det.reasons.append(f"{len(absorbed)} proyecto(s) multi-módulo tratados como un componente cada uno")
    root_pkg = root / "package.json"
    if root_pkg.exists() and '"workspaces"' in _read(root_pkg):
        det.reasons.append("package.json con workspaces")
    comps = list(by_dir.values())
    monorepo = any(r.startswith(("marcador de monorepo", "package.json con workspaces")) for r in det.reasons)
    if monorepo and len(comps) > 1:  # la raíz de un workspace JS es orquestación, no un componente
        comps = [c for c in comps if not (c.path == "." and c.kind == "libreria")]
    comps = [c.model_copy(update={"repo": c.path != "." and (root / c.path / ".git").exists()}) for c in comps]
    det.multi_repo = not det.is_git and any(c.repo for c in comps)
    if det.multi_repo:
        det.reasons.append(f"{sum(c.repo for c in comps)} componente(s) con su propio repo git")
    det.components = _unique_names(comps)
    det.language_files = dict(ext.most_common())
    langs = [lang for lang, n in ext.most_common() if n >= 2 or any(lang in c.languages for c in comps)]
    for c in comps:
        langs += [lang for lang in c.languages if lang not in langs]
    det.languages = langs
    det.architecture = _architecture(det, monorepo)
    return det


def _unique_names(comps: list[Component]) -> list[Component]:
    seen: Counter = Counter()
    out = []
    for c in sorted(comps, key=lambda c: c.path):
        seen[c.name] += 1
        out.append(c if seen[c.name] == 1 else c.model_copy(update={"name": f"{c.name}-{seen[c.name]}"}))
    return out


def _architecture(det: Detection, monorepo: bool) -> str:
    comps = det.components
    kinds = Counter(c.kind for c in comps)
    fws = {f for c in comps for f in c.frameworks}
    if not comps:
        if det.file_count <= 5:
            det.reasons.append("carpeta vacía o casi vacía")
            return "nuevo"
        if det.languages and set(det.languages) <= {"shell", "powershell", "python", "javascript"}:
            det.reasons.append("archivos sueltos sin manifiesto")
            return "scripts"
        det.reasons.append("sin manifiestos reconocidos")
        return "documentacion" if not det.languages else "otro"
    if {"module-federation", "single-spa"} & fws or kinds["frontend"] >= 2:
        det.reasons.append(f"{kinds['frontend']} frontends" + (" con federación de módulos" if {"module-federation", "single-spa"} & fws else ""))
        return "microfrontends"
    if kinds["backend"] >= 2:
        det.reasons.append(f"{kinds['backend']} servicios backend")
        return "microservicios"
    if kinds["frontend"] and kinds["backend"]:
        det.reasons.append("frontend y backend en el mismo repo")
        return "fullstack"
    if monorepo:
        return "monorepo"
    only = comps[0].kind if len(comps) == 1 else kinds.most_common(1)[0][0]
    mapping = {"cli": "cli", "libreria": "libreria", "movil": "movil", "escritorio": "escritorio", "datos": "datos-ml",
               "infra": "infraestructura"}
    det.reasons.append(f"componente principal: {only}")
    return mapping.get(only, "monolito")

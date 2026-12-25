"""`orq init`: detecta el proyecto, pregunta lo que falta (con lo detectado como respuesta por defecto) y guarda el perfil."""
from __future__ import annotations

import os
import posixpath
import sqlite3
import subprocess
from pathlib import Path
from types import SimpleNamespace
from typing import Protocol

from rich.console import Console
from rich.prompt import Confirm, Prompt
from rich.table import Table

from . import adr as adr_mod
from . import lucene_index, paths
from .db import Db
from .detect import Detection, detect
from .errors import OrqError
from .jira import JiraClient
from .permissions import PROFILE_HELP, defaults
from . import code_graph, design
from . import trace as tr
from .owners import UI_KINDS, needs_ux
from .profile import (ARCHITECTURES, CHECK_KINDS, MODE_HELP, MODEL_PRESET_HELP, MODEL_PRESETS, MODES,
                      PERMISSION_PROFILES, Adrs, CodeGraph, Design, Commands, Component, Jira, Models, Permissions, ProjectProfile,
                      Quality, Traceability, Workspace, save, slugify)
from .tui import save_settings, settings


class Asker(Protocol):
    def text(self, question: str, default: str = "") -> str: ...
    def choice(self, question: str, choices: list[str], default: str) -> str: ...
    def confirm(self, question: str, default: bool = True) -> bool: ...


class RichAsker:
    def __init__(self, console: Console):
        self.c = console

    def text(self, question: str, default: str = "") -> str:
        return Prompt.ask(question, default=default, console=self.c) or ""

    def choice(self, question: str, choices: list[str], default: str) -> str:
        return Prompt.ask(question, choices=choices, default=default, console=self.c)

    def confirm(self, question: str, default: bool = True) -> bool:
        return Confirm.ask(question, default=default, console=self.c)


class DefaultsAsker:
    """`--yes`: acepta todo lo detectado. `answers` permite fijar respuestas concretas (pruebas, automatización)."""
    def __init__(self, answers: dict[str, object] | None = None):
        self.answers = answers or {}

    def _get(self, question: str, default):
        q = question.strip().lower()
        if any(k.lower() == q for k in self.answers):
            return next(v for k, v in self.answers.items() if k.lower() == q)
        hits = [(k, v) for k, v in self.answers.items() if q.startswith(k.lower())]
        return max(hits, key=lambda kv: len(kv[0]))[1] if hits else default

    def text(self, question: str, default: str = "") -> str:
        return str(self._get(question, default))

    def choice(self, question: str, choices: list[str], default: str) -> str:
        v = str(self._get(question, default))
        if v not in choices:
            raise OrqError(f"respuesta inválida para «{question}»: {v} (opciones: {', '.join(choices)})")
        return v

    def confirm(self, question: str, default: bool = True) -> bool:
        return bool(self._get(question, default))


def _csv(text: str) -> list[str]:
    return [x.strip() for x in text.split(",") if x.strip()]


def show_detection(console: Console, det: Detection) -> None:
    console.rule(f"[bold]Detección: {det.root}")
    console.print(f"Git: {'sí' if det.is_git else 'no'}" + (f" (rama {det.branch}, remote {det.remote or '-'})" if det.is_git else ""))
    console.print(f"Arquitectura sugerida: [bold]{det.architecture}[/] — {'; '.join(det.reasons) or 'sin señales'}")
    console.print("Lenguajes: " + (", ".join(f"{k} ({v})" for k, v in det.language_files.items()) or "ninguno"))
    if det.components:
        t = Table("Componente", "Ruta", "Tipo", "Lenguajes", "Frameworks", "build", "test", "lint", "e2e", "audit")
        for c in det.components:
            t.add_row(c.name, c.path, c.kind, ", ".join(c.languages), ", ".join(c.frameworks),
                      c.commands.build or "-", c.commands.test or "-", c.commands.lint or "-",
                      c.commands.e2e or "-", c.commands.audit or "-")
        console.print(t)
    if det.infra:
        console.print("Infraestructura: " + ", ".join(det.infra[:12]))
    if det.conventions:
        console.print("Convenciones: " + ", ".join(det.conventions))


def _edit_component(ask: Asker, c: Component) -> Component:
    kind = ask.text(f"  Tipo de {c.name}", c.kind)
    langs = _csv(ask.text(f"  Lenguajes de {c.name}", ", ".join(c.languages)))
    return c.model_copy(update={"kind": kind, "languages": langs, "commands": _ask_commands(ask, c.name, c.commands)})


def _ask_commands(ask: Asker, name: str, cur: Commands) -> Commands:
    def q(kind: str, help_: str) -> str | None:
        return ask.text(f"  Comando {kind} de {name} ({help_})", getattr(cur, kind) or "") or None

    return Commands(build=q("build", "vacío = ninguno"), test=q("test", "vacío = ninguno"),
                    lint=q("lint", "vacío = ninguno"),
                    e2e=q("e2e", "extremo a extremo contra el backend real; vacío = ninguno"),
                    audit=q("audit", "dependencias vulnerables; consultivo; vacío = ninguno"),
                    setup=q("setup", "levanta BD o servicios antes de las pruebas, p. ej. docker compose up -d; "
                                     "vacío = ninguno"),
                    run=cur.run, capture=cur.capture)


def _new_components(ask: Asker, languages: list[str]) -> list[Component]:
    out: list[Component] = []
    while ask.confirm("¿Agregar un componente (app, servicio, paquete)?", default=False):
        name = ask.text("  Nombre", f"app{len(out) + 1}")
        out.append(Component(
            name=name, path=ask.text("  Ruta relativa", name), kind=ask.text("  Tipo (frontend, backend, cli, ...)", "otro"),
            languages=_csv(ask.text("  Lenguajes", ", ".join(languages[:1]))),
            frameworks=_csv(ask.text("  Frameworks (separados por coma)", "")),
            commands=_ask_commands(ask, name, Commands())))
    return out


WEB_UI = {"angular", "react", "nextjs", "vue", "nuxt", "svelte", "sveltekit", "astro", "solid"}
BACKEND_KINDS = ("backend", "api", "servicio")


def _compose_setup(ask: Asker, det: Detection, components: list[Component]) -> list[Component]:
    """Si hay docker compose y nadie declaró `setup`, ofrece levantarlo antes de las pruebas (en el primer componente)."""
    compose = next((f for f in det.infra if f.rsplit("/", 1)[-1].startswith(("docker-compose", "compose."))), None)
    if not compose or not components or any(c.commands.setup for c in components):
        return components
    target = next((c for c in components if c.path == "."), components[0])
    rel = posixpath.relpath(compose, target.path if target.path != "." else ".")
    cmd = f"docker compose -f {rel} up -d --wait"
    if not ask.confirm(f"Hay {compose}. ¿Levantarlo antes de las pruebas con `{cmd}`?", False):
        return components
    return [c.model_copy(update={"commands": c.commands.model_copy(update={"setup": cmd})}) if c is target else c
            for c in components]


def _ask_trace(ask: Asker, console: Console, root: Path, corpus: list[str]) -> Traceability:
    console.rule("[bold]Trazabilidad de specs")
    detected = tr.detect_prefixes(tr.corpus_texts(root, corpus)) if corpus else []
    console.print("Los ids que use la spec del proyecto (p. ej. REQ-12, US-4, AC-3) se trazan del requerimiento al plan, "
                  "las pruebas y la evidencia. " + (f"Detectados en el corpus: {', '.join(detected)}." if detected
                                                    else "No se detectaron ids en el corpus."))
    prefixes = _csv(ask.text("Prefijos de ids de spec a trazar (vacío = no trazar)", ", ".join(detected)))
    if not prefixes:
        return Traceability(enabled=False)
    tests = _csv(ask.text("¿Cuáles son criterios de aceptación y exigen una prueba que los cite? (vacío = ninguno)",
                          ", ".join(tr.acceptance_prefixes(prefixes))))
    return Traceability(prefixes=prefixes, test_prefixes=[t for t in tests if t.upper() in {p.upper() for p in prefixes}])


def _ask_quality(ask: Asker, console: Console, architecture: str, components: list[Component]) -> Quality:
    """Solo pregunta lo que aplica al tipo de proyecto: interfaz, backend o ninguno de los dos."""
    ui = needs_ux(SimpleNamespace(architecture=architecture, components=components))
    backend = any(c.kind in BACKEND_KINDS for c in components) or architecture in ("microservicios", "fullstack")
    web = any(set(c.frameworks) & WEB_UI for c in components)
    console.rule("[bold]Calidad")
    q: dict = {}
    if ui:
        q["ui_language"] = ask.text("Idioma de los textos de la interfaz (vacío = el que ya usa el proyecto)", "")
        sizes = ask.text("Anchos de pantalla (px) que recorre el e2e, separados por coma (vacío = los que el producto "
                         "soporte)", "360, 768, 1440" if web else "")
        q["viewports"] = [int(x) for x in _csv(sizes)]
        q["require_axe"] = ask.confirm("¿El proyecto exige accesibilidad automática en todas las pantallas?", False)
    if backend and (ui or any(c.commands.e2e for c in components)):
        q["real_backend_e2e"] = ask.confirm("¿Las e2e corren contra el backend real (sin simular la API propia)?", True)
    adv = _csv(ask.text(f"Comandos que solo avisan sin bloquear ({', '.join(CHECK_KINDS)})", "audit"))
    q["advisory_checks"] = [a for a in adv if a in CHECK_KINDS]
    return Quality(**q)


def _ask_design(ask: Asker, console: Console, root: Path, architecture: str,
                components: list[Component]) -> tuple[Design, list[Component]]:
    """Diseño de referencia (ADR 0040). Solo si hay interfaz. El código del prototipo no se registra como componente."""
    if not needs_ux(SimpleNamespace(architecture=architecture, components=components)):
        return Design(), components
    console.rule("[bold]Diseño de referencia")
    console.print("  Si las pantallas ya están diseñadas (un prototipo, capturas), los agentes las siguen y al terminar se "
                  "comparan con lo construido.")
    source = ask.text("Carpeta del diseño, relativa a la raíz (vacío = no hay)", "")
    if not source:
        return Design(), components
    d = Design(source=source, ref=ask.text("Etiqueta o commit del diseño (una rama no vale, porque se mueve)", ""),
               paths=_csv(ask.text("Qué se toma de esa versión, relativo a esa carpeta (capturas y documentos, no código)", "")),
               index=ask.text("Archivo que liga cada id de pantalla con sus imágenes (vacío = el id va en el nombre)", ""),
               screen_pattern=ask.text("Expresión regular de los ids de pantalla", ""),
               preflight_screen=ask.text("ID de la pantalla conocida para probar capture en la base", ""),
               capture_static_dir=ask.text("Carpeta del componente que el servidor de captura sirve en /", "public"))
    kept = [c for c in components if c.path != d.source and not c.path.startswith(d.source + "/")]
    if len(kept) < len(components):
        console.print("  El diseño no se construye: se quitó de los componentes.")
    out = []
    for c in kept:
        if c.kind in UI_KINDS and not c.commands.capture:
            cmd = ask.text(f"Comando que captura las pantallas de {c.name} (contrato en docs/capture-adapter-contract.md)", "")
            c = c.model_copy(update={"commands": c.commands.model_copy(update={"capture": cmd or None})})
        out.append(c)
    return d, out


def run_init(root: Path, ask: Asker, console: Console, force: bool = False) -> ProjectProfile:
    root = root.resolve()
    if not root.is_dir():
        raise OrqError(f"no existe la carpeta {root}")
    _require_runtime()
    _show_runtime(console)
    det = detect(root)
    show_detection(console, det)

    console.rule("[bold]Proyecto")
    name = ask.text("Nombre del proyecto", root.name)
    slug = slugify(name)
    if paths.profile_path(slug).exists() and not force:
        raise OrqError(f"ya existe el perfil '{slug}' ({paths.profile_path(slug)}); usa --force para reconfigurarlo")
    description = ask.text("¿Qué es o qué quieres construir? (una línea)", "")

    console.rule("[bold]Arquitectura")
    for k, v in ARCHITECTURES.items():
        console.print(f"  [cyan]{k}[/]: {v}")
    architecture = ask.choice("Arquitectura", list(ARCHITECTURES), det.architecture)
    notes = ask.text("Notas de arquitectura (capas, patrones, p. ej. 'hexagonal + CQRS')", "")
    if architecture == "otro" and not notes:
        notes = ask.text("Describe la arquitectura", "")

    console.rule("[bold]Lenguajes y componentes")
    languages = _csv(ask.text("Lenguajes (separados por coma)", ", ".join(det.languages)))
    components: list[Component] = []
    for c in det.components:
        if not ask.confirm(f"¿Incluir el componente {c.name} ({c.path})?", True):
            continue
        components.append(_edit_component(ask, c) if ask.confirm(f"¿Ajustar tipo/lenguajes/comandos de {c.name}?", False) else c)
    components += _new_components(ask, languages)
    components = _compose_setup(ask, det, components)
    for c in components:
        languages += [lang for lang in c.languages if lang not in languages]
    conventions = _csv(ask.text("Archivos de convenciones para los agentes", ", ".join(det.conventions)))
    java_ok, java_why = lucene_index.java_ready()
    if not java_ok:
        console.print(f"  [yellow]Lucene:[/] {java_why}. Si dejas el corpus vacío, el orquestador sigue sin índice.")
    corpus = _csv(ask.text("Documentos a indexar con Lucene (specs, requerimientos, fuente de verdad; rutas relativas)", ""))
    if corpus and not java_ok:
        if ask.confirm("¿Seguir sin índice Lucene y dejar el corpus vacío?", True):
            console.print("  Corpus vacío. Instala un JDK 21 y vuelve a correr `orq init --force` para indexar.")
            corpus = []
        else:
            raise OrqError(f"{java_why}. Instala un JDK 21 (java y javac) y vuelve a correr orq init")
    trace = _ask_trace(ask, console, root, corpus)
    quality = _ask_quality(ask, console, architecture, components)
    ref_design, components = _ask_design(ask, console, root, architecture, components)

    console.rule("[bold]Permisos y modos")
    for k, v in MODE_HELP.items():
        console.print(f"  modo [magenta]{k}[/]: {v}")
    for k, v in PROFILE_HELP.items():
        console.print(f"  [cyan]{k}[/]: {v}")
    level = ask.choice("Perfil de permisos", list(PERMISSION_PROFILES), "equilibrado")
    commands = list(dict.fromkeys(cmd for c in components for _, cmd in c.commands.items()))
    perms, gates = defaults(level, det, commands)
    if ask.confirm("¿Personalizar los permisos?", False):
        perms = perms.model_copy(update={
            "write_paths": _csv(ask.text("Rutas donde los agentes pueden escribir", ", ".join(perms.write_paths))),
            "protected_paths": _csv(ask.text("Rutas protegidas (nadie escribe)", ", ".join(perms.protected_paths))),
            "secret_paths": _csv(ask.text("Rutas secretas (nadie lee)", ", ".join(perms.secret_paths))),
            "allowed_commands": _csv(ask.text("Comandos que el implementador puede ejecutar", ", ".join(perms.allowed_commands))),
            "command_prefixes": ask.confirm("¿Permitir esos comandos con argumentos extra?", perms.command_prefixes),
            "network": ask.confirm("¿Acceso a internet (WebFetch/WebSearch)?", perms.network),
            "modes": _csv(ask.text(f"Modos permitidos ({', '.join(MODES)})", ", ".join(perms.modes))),
        })
        perms = type(perms).model_validate(perms.model_dump())
        gates = gates.model_copy(update={
            "max_retries": int(ask.text("Reintentos implementador↔revisor antes de escalar", str(gates.max_retries))),
            "max_auto_tasks": int(ask.text("Tareas que full puede lanzarse solo por corrida", str(gates.max_auto_tasks))),
        })

    console.rule("[bold]Modelos")
    runner = ask.choice("Motor de agentes", ["claude", "fake"], "claude")
    for preset_name, desc in MODEL_PRESET_HELP.items():
        console.print(f"  [cyan]{preset_name}[/]: {desc}")
    preset = ask.choice("Modelos por rol", list(MODEL_PRESET_HELP), "opusplan")
    if preset == "personalizado":
        roles = (ask.text("Modelo del planificador", "opus"), ask.text("Modelo del implementador", "sonnet"),
                 ask.text("Modelo del revisor", "sonnet"))
        security = ask.text("Modelo de seguridad", "sonnet")
    else:
        roles = MODEL_PRESETS[preset]
        security = roles[2]
    timeout_s = int(ask.text("Tope por llamada de agente, en segundos (si se pasa, continúa una vez sobre lo que hizo)",
                             "1200"))
    models = Models(runner=runner, planner=roles[0], implementer=roles[1], reviewer=roles[2],  # type: ignore[arg-type]
                    security=security, timeout_s=timeout_s)
    gates = gates.model_copy(update={"max_task_minutes": int(ask.text(
        "Minutos de trabajo activo por tarea antes de dejar de reintentar (0 = sin tope)", "0"))})

    workspace, perms = _ask_git(ask, console, det, root, components, perms)
    adrs = _ask_adr(ask, console, root, components)
    jira = _ask_jira(ask, console, slug)
    cg = _ask_code_graph(ask, console, architecture)
    _ask_tui(ask, console)

    profile = ProjectProfile(name=name, slug=slug, root=str(root), description=description, architecture=architecture,
                             architecture_notes=notes, languages=languages, components=components,
                             conventions=conventions, corpus=corpus, permissions=perms, models=models, gates=gates,
                             workspace=workspace, jira=jira, code_graph=cg, trace=trace, quality=quality,
                             adr=adrs, design=ref_design)
    path = save(profile)
    db = Db()
    try:
        db.upsert_project(slug, name, str(root), str(path))
    finally:
        db.close()
    if cg.enabled:
        _install_code_graph(profile, console)
    if profile.corpus:
        _install_lucene(profile, console)
    console.rule("[bold green]Listo")
    console.print(f"Perfil guardado en {path}")
    try:
        ref = design.load(profile)
        if ref:
            bare = sum(1 for s in ref.screens.values() if not s.images)
            console.print(f"Diseño {ref.ref}: {len(ref.screens)} pantallas ({bare} sin imagen). Detalle: orq design --project {slug}")
    except OrqError as e:
        console.print(f"[yellow]Diseño de referencia:[/] {e}")
    for line in adr_mod.ProjectAdrs(profile).describe():
        console.print(line)
    if perms.git != "push_branch" and workspace.isolation != "in_place":
        console.print("  Los ADR viajan con git: con esta configuración el orquestador no sube cambios, así que otra "
                      "máquina los verá solo cuando alguien haga push.")
    console.print(f"Siguiente: orq task new --project {slug} --mode verify --title \"...\" --requirement \"...\"")
    return profile


def _ask_git(ask: Asker, console: Console, det: Detection, root: Path, components: list[Component],
             perms: Permissions) -> tuple[Workspace, Permissions]:
    console.rule("[bold]Git: aislamiento, commits y subida de cambios")
    is_git = det.is_git
    repo_comps = [c for c in components if c.repo]
    if not is_git and not repo_comps and ask.confirm(
            "El proyecto no usa git. ¿Inicializarlo (git init + commit inicial)? Permite trabajar en ramas aisladas.", False):
        _git_init(root)
        is_git = True
    choices = (["worktree"] if is_git else []) + (["multi_repo"] if repo_comps else []) + ["in_place"]
    console.print("  worktree: rama orq/<tarea> del repo raíz · multi_repo: una rama orq/<tarea> en cada repo de "
                  "componente que toque la tarea · in_place: directo en tu carpeta (sin commits ni push)")
    isolation = ask.choice("Aislamiento de cada tarea", choices, choices[0])
    if isolation == "in_place":
        return Workspace(isolation="in_place"), perms.model_copy(update={"git": "none"})
    base = ask.text("Rama base de las tareas (vacío = la rama actual de cada repo)",
                    (det.branch or "") if isolation == "worktree" else "") or None
    commits = ask.confirm("¿El orquestador hace commit de cada tarea en su rama orq/<tarea>?", True)
    push = commits and ask.confirm("¿El orquestador puede SUBIR cambios (git push de la rama orq/<tarea>; nunca a la "
                                   "rama base)?", perms.git == "push_branch")
    remote = det.remote or "origin"
    push_modes = perms.push_modes
    if push:
        remote = ask.text("Remote al que sube", remote)
        which = ask.choice("¿En qué modos sube? (supervised = después de tu aprobación)", ["ambos", "supervised", "full"],
                           "ambos")
        push_modes = ["supervised", "full"] if which == "ambos" else [which]
    git = "push_branch" if push else "local_commit" if commits else "none"
    return (Workspace(isolation=isolation, base_branch=base, remote=remote),  # type: ignore[arg-type]
            perms.model_copy(update={"git": git, "push_modes": push_modes}))


def _ask_adr(ask: Asker, console: Console, root: Path, components: list[Component]) -> Adrs:
    """ADR 0036: los ADR del proyecto viven en docs/adr de cada repo. El init crea las carpetas y elige el principal."""
    console.rule("[bold]ADR del proyecto")
    console.print("  Las decisiones que el orquestador tome sobre este proyecto se guardan en docs/adr de sus repos, para "
                  "que viajen con git. No se guardan en ORQ_HOME.")
    adr_dir = ask.text("Carpeta de ADR dentro de cada repo", "docs/adr")
    repo_comps = [c for c in components if c.repo]
    primary = ""
    if len(repo_comps) > 1:
        names = [c.name for c in repo_comps]
        console.print("  Una decisión que cruza componentes se guarda una sola vez, en el componente principal.")
        primary = ask.choice("Componente principal para los ADR", names, names[0])
    adrs = Adrs(dir=adr_dir, primary=primary)
    for loc in adr_mod.locations(ProjectProfile(name="x", slug="x", root=str(root), architecture="otro",
                                                components=components, adr=adrs)):
        target = loc.root / adr_dir
        if loc.root.is_dir() and not target.exists():
            target.mkdir(parents=True, exist_ok=True)
            console.print(f"  Creada {target}")
    return adrs


def _ask_jira(ask: Asker, console: Console, slug: str) -> Jira:
    console.rule("[bold]Jira")
    if not ask.confirm("¿Conectar Jira a este proyecto?", False):
        return Jira()
    host = ask.text("Sitio de Jira (<sitio>.atlassian.net)", "")
    email = ask.text("Correo de la cuenta dueña del token", "")
    token_env = ask.text("Variable de entorno con el token (el token nunca se guarda)", "JIRA_API_TOKEN")
    console.print(f"  {token_env}: {'definida' if os.environ.get(token_env) else '[yellow]NO definida[/] (defínela antes de usar Jira)'}")
    keys = [k.upper() for k in _csv(ask.text("Claves de proyecto (separadas por coma, vacío = todas)", ""))]
    jql = ask.text("JQL de la bandeja de entrada", Jira().jql)
    label = ask.text("Etiqueta para que `orq auto` tome tickets solo (vacío = no tomar solo)", "orq")
    mode = ask.choice("Modo de las tareas tomadas automáticamente", list(MODES), "full") if label else "full"
    console.print("  read: solo lee · comment: comenta el resultado · comment_transition: además mueve el ticket")
    write = ask.choice("¿Qué puede hacer el orquestador en Jira?", ["read", "comment", "comment_transition"], "read")
    done = ask.text("Transición al terminar (p. ej. 'En revisión')", "") if write == "comment_transition" else ""
    cfg = Jira(enabled=True, host=host, email=email, token_env=token_env, project_keys=keys, jql=jql, auto_label=label,
               auto_mode=mode, write=write, done_transition=done)  # type: ignore[arg-type]
    if os.environ.get(token_env) and ask.confirm("¿Probar la conexión ahora (solo lectura)?", True):
        try:
            console.print(f"  Conectado como {JiraClient(cfg).myself()}")
        except OrqError as e:
            console.print(f"  [red]No se pudo conectar:[/] {e}")
    return cfg


def _ask_code_graph(ask: Asker, console: Console, architecture: str) -> CodeGraph:
    console.rule("[bold]Mapa de código (Graphify)")
    console.print("  Lucene indexa specs y requerimientos. Graphify indexa la estructura del código (calls, imports)")
    console.print("  bajo ORQ_HOME y se lo pasa al explorador. No escribe en el proyecto ni usa Obsidian en el runtime.")
    console.print("  Si aceptas, el orquestador instala Graphify solo (hace falta internet). Si no, trabaja sin mapa.")
    default_on = architecture not in ("documentacion", "nuevo", "scripts")
    if not ask.confirm("¿Instalar Graphify y construir el mapa de código para este proyecto?", default_on):
        return CodeGraph(enabled=False)
    exclude_tests = ask.confirm("¿Excluir pruebas del mapa (recomendado: menos ruido para el explorador)?", True)
    extra = _csv(ask.text("Patrones extra a ignorar (como .graphifyignore, separados por coma; vacío = ninguno)", ""))
    return CodeGraph(enabled=True, exclude_tests=exclude_tests, ignore=extra)


def _require_runtime() -> None:
    """SQLite y LangGraph no se preguntan: sin ellos el orquestador no puede abrir."""
    problems = []
    try:
        sqlite3.connect(":memory:").close()
    except sqlite3.Error as e:
        problems.append(f"SQLite no responde en este Python ({e}). Reinstala Python 3.13 desde python.org.")
    try:
        import langgraph  # noqa: F401
    except ImportError:
        problems.append("LangGraph no está instalado. En el repo: "
                        "py -3.13 -m venv .venv ; .venv\\Scripts\\python.exe -m pip install -e \".[dev]\"")
    if problems:
        raise OrqError(" ".join(problems))


def _show_runtime(console: Console) -> None:
    console.rule("[bold]Entorno")
    console.print("  SQLite y LangGraph vienen con el orquestador: no se instalan en este paso.")
    ok, why = lucene_index.java_ready()
    if ok:
        console.print(f"  Lucene: {why}. Los jars se bajan al guardar el perfil si declaras documentos.")
    else:
        console.print(f"  [yellow]Lucene:[/] {why}. El init puede seguir; el índice no se construye hasta tener JDK 21.")
    console.print("  Graphify: opcional. Más adelante el init pregunta si lo instala solo.")


def _install_lucene(profile: ProjectProfile, console: Console) -> None:
    console.rule("[bold]Instalando índice Lucene")
    try:
        lucene_index.prepare()
        docs = lucene_index.sync(profile)
        console.print(f"  Indexados {len(docs)} documento(s) en {paths.index_dir(profile.slug)}")
        if not docs:
            console.print("  El corpus no tiene textos indexables (.md, .txt, .rst, .adoc).")
    except OrqError as e:
        console.print(f"  [yellow]Índice pendiente:[/] {e}")
        console.print(f"  El perfil guardó el corpus. Reintenta con: orq index --project {profile.slug}")


def _install_code_graph(profile: ProjectProfile, console: Console) -> None:
    console.rule("[bold]Instalando mapa de código")
    try:
        code_graph.ensure_tool()
        console.print(f"  Graphify en {paths.graphify_tool_dir()}")
        info = code_graph.sync(profile, force=True)
        console.print(f"  Grafo: {info.get('nodes', 0)} nodos, {info.get('edges', 0)} edges → {info.get('path')}")
        console.print("  Reconstruir o consultar: orq map --project " + profile.slug)
    except OrqError as e:
        console.print(f"  [yellow]Mapa pendiente:[/] {e}")
        console.print(f"  El perfil quedó con code_graph.enabled; reintenta con: orq map --project {profile.slug}")


def _ask_tui(ask: Asker, console: Console) -> None:
    console.rule("[bold]TUI")
    auto = ask.confirm("¿Abrir el TUI (tareas, gates, backlog) automáticamente en otra terminal al usar el orquestador?",
                       settings().get("tui_autostart", True))
    save_settings(tui_autostart=auto)


def _git_init(root: Path) -> None:
    for args in (["init", "-q"], ["add", "-A"],
                 ["-c", "user.name=orq", "-c", "user.email=orq@localhost", "commit", "-q", "--allow-empty", "-m",
                  "orq: commit inicial"]):
        proc = subprocess.run(["git", *args], cwd=root, capture_output=True, text=True)
        if proc.returncode != 0:
            raise OrqError(f"git {' '.join(args)} falló: {proc.stderr.strip()}")

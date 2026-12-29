"""Perfil de proyecto: lo que `orq init` descubre y el usuario confirma. Es la ÚNICA fuente de configuración por proyecto."""
from __future__ import annotations

import re
import tomllib
import unicodedata
from pathlib import Path
from typing import Literal

import tomli_w
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator

from . import paths
from .errors import ConfigError

DEFAULT_IGNORE = ["**/__pycache__/**", "**/*.pyc", "**/.pytest_cache/**", "**/.mypy_cache/**", "**/.ruff_cache/**",
                  "**/.tox/**", "**/node_modules/**", "**/.gradle/**", "**/.DS_Store", "**/Thumbs.db",
                  # Salidas de pruebas y builds: el tester no las "cambió", las generó el comando.
                  "**/coverage/**", "**/htmlcov/**", "**/.coverage", "**/.coverage.*", "**/.nyc_output/**",
                  "**/test-results/**", "**/playwright-report/**", "**/blob-report/**", "**/junit*.xml",
                  "**/target/**", "**/dist/**", "**/.next/**", "**/.angular/**", "**/.vite/**", "**/*.tsbuildinfo"]

# (planificador, implementador, revisor)
MODEL_PRESETS = {
    "opusplan": ("opus", "sonnet", "sonnet"),
    "opus": ("opus", "opus", "opus"),
    "sonnet": ("sonnet", "sonnet", "sonnet"),
}
MODEL_PRESET_HELP = {
    "opusplan": "Opus piensa el plan; Sonnet implementa y revisa (recomendado)",
    "opus": "Opus en todos los roles (más caro)",
    "sonnet": "Sonnet en todos los roles (más barato)",
    "personalizado": "elegir el modelo de cada rol",
}

ARCHITECTURES = {
    "monolito": "Una sola aplicación desplegable",
    "microservicios": "Varios servicios backend independientes",
    "microfrontends": "Varios frontends que se componen en una app",
    "fullstack": "Frontend y backend en el mismo proyecto",
    "monorepo": "Varios paquetes o apps en un repo con herramienta de workspace",
    "libreria": "Paquete reutilizable (SDK, librería)",
    "cli": "Herramienta de línea de comandos",
    "movil": "App móvil",
    "escritorio": "App de escritorio",
    "datos-ml": "Datos, notebooks, ML",
    "infraestructura": "IaC, pipelines, despliegue",
    "scripts": "Automatizaciones y scripts sueltos",
    "documentacion": "Docs, contenido, sitio estático",
    "nuevo": "Proyecto desde cero (aún sin código)",
    "otro": "Otra arquitectura (descríbela)",
}
# verify     = solo analiza y propone (nada se escribe).
# supervised = implementa, pero CADA gate espera a una persona; nada se aprueba solo.
# full       = autónomo: el orquestador lanza y aprueba; lo que necesita decisión va al backlog sin detenerse.
#              Solo se detiene en casos críticos (ver graph.critical_reasons).
MODES = ("verify", "supervised", "full")
MODE_HELP = {
    "verify": "Solo analiza y propone un plan. No escribe nada.",
    "supervised": "Implementa con intervención humana: cada aprobación espera a una persona.",
    "full": "Autónomo: se aprueba solo; lo que necesita decisión va al backlog; solo se detiene en casos críticos.",
}
PERMISSION_PROFILES = ("estricto", "equilibrado", "autonomo")
GitPolicy = Literal["none", "local_commit", "push_branch"]


def slugify(text: str, limit: int = 40) -> str:
    s = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode().lower()
    return re.sub(r"[^a-z0-9]+", "-", s).strip("-")[:limit].strip("-") or "proyecto"


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid")


CHECK_KINDS = ("build", "test", "lint", "e2e", "audit")


class Commands(_Model):
    build: str | None = None
    test: str | None = None
    lint: str | None = None
    e2e: str | None = None     # pruebas de extremo a extremo (contra el backend real; ADR 0020)
    audit: str | None = None   # auditoría de dependencias (npm audit, pip-audit…); consultiva por omisión
    setup: str | None = None   # levanta lo que las pruebas necesitan (BD, colas) antes de los checks; no es un check
    run: str | None = None
    capture: str | None = None  # deja capturas de las pantallas pedidas para compararlas con el diseño (ADR 0040)

    def items(self) -> list[tuple[str, str]]:
        """Comandos de verificación que corre el orquestador, en orden."""
        return [(k, v) for k in CHECK_KINDS if (v := getattr(self, k))]


class Component(_Model):
    name: str
    path: str = "."  # relativo a la raíz del proyecto, con '/'
    kind: str = "otro"  # libre: frontend, backend, libreria, cli, movil, infra, datos, docs...
    languages: list[str] = []
    frameworks: list[str] = []
    package_manager: str | None = None
    commands: Commands = Commands()
    repo: bool = False  # el componente es su propio repo git (proyectos multi-repo)

    @field_validator("path")
    @classmethod
    def _rel(cls, v: str) -> str:
        v = v.replace("\\", "/").strip() or "."
        if v.startswith("/") or re.match(r"^[A-Za-z]:", v) or ".." in v.split("/"):
            raise ValueError(f"la ruta del componente debe ser relativa y sin '..': {v!r}")
        return v.rstrip("/") or "."


class Permissions(_Model):
    profile: str = "equilibrado"
    read_paths: list[str] = ["**"]
    write_paths: list[str] = ["**"]
    protected_paths: list[str] = []   # nadie escribe aquí
    secret_paths: list[str] = []      # nadie lee ni escribe aquí
    allowed_commands: list[str] = []  # comandos que el implementador puede ejecutar
    command_prefixes: bool = False    # True = cada comando permitido vale también con argumentos extra
    network: bool = False             # WebFetch/WebSearch para los agentes
    git: GitPolicy = "local_commit"   # git siempre lo ejecuta el orquestador, nunca un agente
    push_modes: list[str] = ["supervised", "full"]  # con git = push_branch: en qué modos se sube la rama orq/<tarea>
    modes: list[str] = list(MODES)

    @field_validator("push_modes")
    @classmethod
    def _push_modes(cls, v: list[str]) -> list[str]:
        bad = [m for m in v if m not in ("supervised", "full")]
        if bad:
            raise ValueError(f"push_modes inválidos {bad}: solo supervised y full escriben código")
        return list(dict.fromkeys(v))

    @field_validator("profile")
    @classmethod
    def _profile(cls, v: str) -> str:
        if v not in PERMISSION_PROFILES:
            raise ValueError(f"perfil de permisos desconocido: {v} (usa {', '.join(PERMISSION_PROFILES)})")
        return v

    @field_validator("modes")
    @classmethod
    def _modes(cls, v: list[str]) -> list[str]:
        bad = [m for m in v if m not in MODES]
        if bad or not v:
            raise ValueError(f"modos inválidos {v}: usa un subconjunto de {list(MODES)}")
        return list(dict.fromkeys(v))


class Models(_Model):
    # Por omisión "opusplan": Opus piensa (planificador); Sonnet ejecuta (implementador y revisor).
    runner: Literal["claude", "fake"] = "claude"
    runner_path: str = ""  # vacío = buscar en PATH
    explorer: str = "sonnet"    # lee el proyecto y arma el contexto del plan
    planner: str = "opus"       # piensa el plan, sin escribir
    ux: str = "sonnet"          # solo si el proyecto tiene interfaz
    implementer: str = "sonnet"
    tester: str = "sonnet"      # escribe las pruebas de su zona
    e2e: str = "sonnet"
    devops: str = "sonnet"      # solo infraestructura
    reviewer: str = "sonnet"
    security: str = "sonnet"    # revisa el diff por riesgos de construcción, después del revisor
    visual: str = "sonnet"      # compara la pantalla construida con el diseño de referencia
    po: str = "sonnet"          # decide si una nota del backlog sigue abierta
    timeout_s: int = 1200              # tope por llamada de agente
    timeouts: dict[str, int] = {}      # tope propio por rol (p. ej. {implementer = 2400, reviewer = 600})
    timeout_retries: int = Field(1, ge=0, le=3)  # veces que un agente cortado por tiempo continúa sobre lo que ya hizo

    @field_validator("timeouts")
    @classmethod
    def _timeouts(cls, v: dict[str, int]) -> dict[str, int]:
        roles = {"explorer", "planner", "ux", "implementer", "tester", "e2e", "devops", "reviewer", "security", "visual",
                 "po"}
        bad = [k for k in v if k not in roles]
        if bad:
            raise ValueError(f"roles desconocidos en timeouts: {bad} (usa {', '.join(sorted(roles))})")
        if any(s < 60 for s in v.values()):
            raise ValueError("cada tope de timeouts debe ser de al menos 60 s")
        return v

    def timeout_for(self, role: str) -> int:
        return self.timeouts.get(role, self.timeout_s)

    @property
    def preset(self) -> str:
        for name, roles in MODEL_PRESETS.items():
            if (self.planner, self.implementer, self.reviewer) == roles:
                return name
        return "personalizado"


class Gates(_Model):
    """Quién aprueba lo decide el MODO de la tarea, no el perfil. Aquí solo van los límites."""
    max_retries: int = Field(2, ge=0, le=10)       # vueltas implementador<->revisor antes de escalar
    command_timeout_s: int = 900
    max_auto_tasks: int = Field(10, ge=0, le=100)  # full: tareas que el orquestador puede lanzarse solo por corrida de `orq auto`
    max_plan_revisions: int = Field(5, ge=0, le=20)  # vueltas de `gate revise|edit` sobre el plan de una tarea
    max_task_minutes: int = Field(0, ge=0)  # tiempo activo (agentes + comandos) por tarea antes de dejar de reintentar; 0 = sin tope


class Workspace(_Model):
    # worktree = un worktree del repo raíz · multi_repo = un worktree por componente que es su propio repo (solo los que
    # toca el plan) · in_place = se trabaja directo en la carpeta del proyecto
    isolation: Literal["worktree", "multi_repo", "in_place"] = "worktree"
    base_branch: str | None = None  # None = la rama actual de cada repo
    remote: str | None = None
    merge_on_close: bool = False  # tras el cierre, fusiona orq/<tarea> a la base con --no-ff
    # Artefactos que generan las pruebas/builds: nunca cuentan como cambio de la tarea ni entran al commit.
    ignore: list[str] = Field(default_factory=lambda: list(DEFAULT_IGNORE))

    @field_validator("ignore")
    @classmethod
    def _with_default_ignore(cls, v: list[str]) -> list[str]:
        """Los perfiles ya guardados conservan sus patrones y ganan los artefactos de prueba que se añadieron después."""
        return list(dict.fromkeys([*v, *DEFAULT_IGNORE]))


JiraWrite = Literal["read", "comment", "comment_transition"]


class Jira(_Model):
    """El token NUNCA va aquí: se lee de la variable de entorno `token_env`."""
    enabled: bool = False
    host: str = ""                  # <sitio>.atlassian.net
    email: str = ""
    token_env: str = "JIRA_API_TOKEN"
    project_keys: list[str] = []
    jql: str = "assignee = currentUser() AND statusCategory != Done ORDER BY priority DESC, key ASC"
    auto_label: str = ""            # full: `orq auto` toma solo los tickets del JQL con esta etiqueta
    auto_mode: Literal["verify", "supervised", "full"] = "full"
    write: JiraWrite = "read"       # read = solo lee · comment = comenta el resultado · comment_transition = además mueve estado
    done_transition: str = ""       # nombre de la transición al cerrar (p. ej. "En revisión")
    base_url: str = ""              # solo pruebas: sustituye https://<host>

    @field_validator("host")
    @classmethod
    def _host(cls, v: str) -> str:
        v = v.strip().removeprefix("https://").rstrip("/")
        if v and not re.fullmatch(r"[A-Za-z0-9-]+\.atlassian\.net", v):
            raise ValueError(f"host de Jira inválido: {v!r} (se espera <sitio>.atlassian.net)")
        return v

    @model_validator(mode="after")
    def _complete(self):
        if self.enabled and (not self.host or not self.email):
            raise ValueError("Jira habilitado requiere host y email")
        return self


class Traceability(_Model):
    """Ids de spec que el plan debe cubrir y la evidencia que se exige (ADR 0019).

    Nada viene fijo: cada proyecto declara sus prefijos (el init los propone a partir del corpus). Sin prefijos ni
    `id_pattern`, no se traza nada y el flujo es el de siempre."""
    enabled: bool = True
    prefixes: list[str] = []        # p. ej. los que use la spec del proyecto: REQ, US, AC, RN, HU…
    id_pattern: str = ""            # avanzado: expresión regular propia; reemplaza a `prefixes`
    test_prefixes: list[str] = []   # prefijos de criterios de aceptación: solo cuentan con una prueba que los cite

    @field_validator("prefixes", "test_prefixes")
    @classmethod
    def _prefixes(cls, v: list[str]) -> list[str]:
        out = [p.strip().upper().rstrip("-") for p in v if p.strip()]
        bad = [p for p in out if not re.fullmatch(r"[A-Z][A-Z0-9_]{0,11}", p)]
        if bad:
            raise ValueError(f"prefijos inválidos {bad}: letras y dígitos, empezando por letra (p. ej. REQ, AC)")
        return list(dict.fromkeys(out))

    @field_validator("id_pattern")
    @classmethod
    def _pattern(cls, v: str) -> str:
        try:
            re.compile(v)
        except re.error as e:
            raise ValueError(f"id_pattern no es una expresión regular válida: {e}") from e
        return v

    def pattern(self) -> str | None:
        if not self.enabled:
            return None
        if self.id_pattern:
            return self.id_pattern
        if not self.prefixes:
            return None
        return r"\b(?:" + "|".join(re.escape(p) for p in self.prefixes) + r")-\d+\b"


class Quality(_Model):
    """Lo que se exige a los agentes y a los comandos, sin atarse a un stack ni a un proyecto (ADR 0020).
    El init propone los valores según lo que detecta; aquí solo hay neutros."""
    real_backend_e2e: bool = True               # si el proyecto tiene backend, el e2e no simula su propia API
    viewports: list[int] = []                   # anchos (px) que el e2e recorre; vacío = los que el producto soporte
    ui_language: str = ""                       # idioma de la interfaz; vacío = el que ya usa el proyecto
    advisory_checks: list[str] = ["audit"]      # sus fallos se reportan pero no provocan reintentos
    require_axe: bool = False                  # exigir axe en cada pantalla del contrato de diseño

    @field_validator("viewports")
    @classmethod
    def _viewports(cls, v: list[int]) -> list[int]:
        if any(w < 200 or w > 8000 for w in v):
            raise ValueError(f"viewports fuera de rango (200-8000 px): {v}")
        return sorted(dict.fromkeys(v))

    @field_validator("advisory_checks")
    @classmethod
    def _advisory(cls, v: list[str]) -> list[str]:
        bad = [k for k in v if k not in CHECK_KINDS]
        if bad:
            raise ValueError(f"advisory_checks inválidos {bad}: usa {', '.join(CHECK_KINDS)}")
        return list(dict.fromkeys(v))


class CodeGraph(_Model):
    """Mapa estructural del código vía Graphify (ADR 0018). El grafo vive en ORQ_HOME, no en el proyecto."""
    enabled: bool = False
    exclude_tests: bool = True
    ignore: list[str] = []  # patrones extra estilo .graphifyignore (relativos al proyecto)


class Adrs(_Model):
    """ADR del proyecto (ADR 0036): viven en `docs/adr` de cada repo del proyecto y viajan con git."""
    dir: str = "docs/adr"   # relativo a cada repo-componente (o a la raíz si el proyecto es un solo repo)
    primary: str = ""       # componente que guarda las decisiones que cruzan componentes (vacío = el primer repo)

    @field_validator("dir")
    @classmethod
    def _dir(cls, v: str) -> str:
        v = v.replace("\\", "/").strip().strip("/")
        if not v or v.startswith("/") or re.match(r"^[A-Za-z]:", v) or ".." in v.split("/"):
            raise ValueError(f"adr.dir debe ser una ruta relativa sin '..': {v!r}")
        return v


class Design(_Model):
    """Diseño de referencia (ADR 0040): qué carpeta, en qué versión fija y qué se toma de ella. Vacío = no hay."""
    source: str = ""            # carpeta del diseño, relativa a la raíz del proyecto; puede ser su propio repo
    ref: str = ""               # etiqueta o commit; una rama no vale porque se mueve
    paths: list[str] = []       # qué se toma de esa versión (capturas, documentos), relativo a `source`
    index: str = ""             # archivo que liga ids de pantalla con imágenes; vacío = el id va en el nombre del archivo
    screen_pattern: str = ""    # expresión regular de los ids de pantalla
    components: list[str] = []  # componentes a los que aplica; vacío = los que tienen interfaz
    preflight_screen: str = ""  # ID de pantalla que el adaptador puede abrir en el commit base
    capture_static_dir: str = "public"  # directorio servido en / por el servidor de captura

    @field_validator("source", "index", "capture_static_dir")
    @classmethod
    def _rel(cls, v: str) -> str:
        return _relative(v, "design")

    @field_validator("paths")
    @classmethod
    def _paths(cls, v: list[str]) -> list[str]:
        return list(dict.fromkeys(p for raw in v if (p := _relative(raw, "design.paths"))))

    @field_validator("ref")
    @classmethod
    def _ref(cls, v: str) -> str:
        v = v.strip()
        if v and not re.fullmatch(r"[A-Za-z0-9][\w./-]*", v):
            raise ValueError(f"design.ref inválido: {v!r}")
        return v

    @field_validator("screen_pattern")
    @classmethod
    def _pattern(cls, v: str) -> str:
        try:
            if v and re.compile(v).match(""):
                raise ValueError("design.screen_pattern coincide con un texto vacío")
        except re.error as e:
            raise ValueError(f"design.screen_pattern no es una expresión regular válida: {e}") from e
        return v

    @model_validator(mode="after")
    def _complete(self):
        missing = [k for k in ("ref", "paths", "screen_pattern") if self.source and not getattr(self, k)]
        if missing:
            raise ValueError(f"design.source necesita también {', '.join('design.' + m for m in missing)}")
        return self


def _relative(raw: str, label: str) -> str:
    v = raw.replace("\\", "/").strip().removeprefix("./").rstrip("/")
    if v.startswith(("/", ":")) or re.match(r"^[A-Za-z]:", v) or ".." in v.split("/") or v == ".":
        raise ValueError(f"{label} debe ser una ruta relativa, dentro de la carpeta y sin '..': {raw!r}")
    return v


class StackReady(_Model):
    tcp: int | None = None   # puerto en localhost
    http: str | None = None  # URL; vale cualquier respuesta menor a 500
    cmd: str | None = None   # comando que sale con 0 cuando el servicio está listo
    timeout_s: int = Field(120, ge=1, le=1800)


class StackService(_Model):
    """Un servicio de la pila de pruebas (ADR 0043): un contenedor Docker o un proceso desacoplado."""
    name: str
    kind: Literal["docker", "process"] = "process"
    image: str = ""                  # docker
    ports: list[str] = []            # docker: "host:contenedor", siempre en 127.0.0.1
    volumes: list[str] = []          # docker: "{file:nombre}:/ruta:ro"
    command: str = ""                # process: lo que arranca; docker: argumentos del contenedor
    cwd: str = ""                    # "component:<nombre>" (checkout de la tarea) | "project:<ruta>" | ruta del proyecto
    env: dict[str, str] = {}
    depends_on: list[str] = []
    ready: StackReady = StackReady()
    prepare: str = ""                # construye el artefacto (en cwd)
    artifact: str = ""               # glob desde cwd; se reconstruye si falta o es anterior al último commit
    after_up: str = ""               # una vez por creación del servicio, ya listo (por ejemplo cargar datos demo)

    @field_validator("name")
    @classmethod
    def _name(cls, v: str) -> str:
        if not re.fullmatch(r"[a-z0-9][a-z0-9_-]*", v):
            raise ValueError(f"nombre de servicio inválido: {v!r} (minúsculas, dígitos, - y _)")
        return v

    @model_validator(mode="after")
    def _shape(self) -> "StackService":
        if self.kind == "docker" and not self.image:
            raise ValueError(f"{self.name}: un servicio docker necesita `image`")
        if self.kind == "process" and not self.command:
            raise ValueError(f"{self.name}: un servicio process necesita `command`")
        return self


class StackFile(_Model):
    """Archivo del proyecto copiado al estado de la pila con reemplazos (por ejemplo, la configuración de un proxy)."""
    name: str
    src: str                         # relativa a la raíz del proyecto
    replace: list[tuple[str, str]] = []


class Stack(_Model):
    """Pila de pruebas e2e (ADR 0043). Vacía = el orquestador no levanta nada."""
    services: list[StackService] = []
    files: list[StackFile] = []
    stop: Literal["never", "after_checks"] = "never"  # after_checks = se baja al terminar cada corrida de comandos

    @model_validator(mode="after")
    def _unique(self) -> "Stack":
        names = [s.name for s in self.services]
        if len(names) != len(set(names)):
            raise ValueError("[stack] hay servicios con el mismo nombre")
        return self


class ProjectProfile(_Model):
    version: int = 1
    name: str
    slug: str
    root: str
    description: str = ""
    architecture: str
    architecture_notes: str = ""
    languages: list[str] = []
    components: list[Component] = []
    conventions: list[str] = []  # archivos de reglas del proyecto que se dan a los agentes (AGENTS.md, CLAUDE.md...)
    corpus: list[str] = []  # specs, requerimientos y fuente de verdad escrita que Lucene indexa (ADR 0017)
    corpus_exclude: list[str] = []  # globs dentro del corpus que no se indexan (p. ej. entrada desactualizada)
    permissions: Permissions = Permissions()
    models: Models = Models()
    gates: Gates = Gates()
    workspace: Workspace = Workspace()
    jira: Jira = Jira()
    code_graph: CodeGraph = CodeGraph()
    trace: Traceability = Traceability()
    quality: Quality = Quality()
    adr: Adrs = Adrs()
    design: Design = Design()
    stack: Stack = Stack()

    @field_validator("root")
    @classmethod
    def _long_root(cls, v: str) -> str:
        """Ruta absoluta y larga: en Windows una ruta 8.3 (MARCO~1) no casa con las reglas de permisos del agente."""
        p = Path(v)
        return str(p.resolve()) if p.exists() else v

    @field_validator("corpus")
    @classmethod
    def _corpus(cls, v: list[str]) -> list[str]:
        out = []
        for raw in v:
            p = raw.replace("\\", "/").strip()
            if not p:
                continue
            if p.startswith("/") or re.match(r"^[A-Za-z]:", p) or ".." in p.split("/"):
                raise ValueError(f"la ruta del corpus debe ser relativa y sin '..': {p!r}")
            out.append(p.rstrip("/") or ".")
        return list(dict.fromkeys(out))

    @field_validator("corpus_exclude")
    @classmethod
    def _corpus_exclude(cls, v: list[str]) -> list[str]:
        out = []
        for raw in v:
            p = raw.replace("\\", "/").strip()
            if not p:
                continue
            if p.startswith("/") or re.match(r"^[A-Za-z]:", p) or ".." in p.split("/"):
                raise ValueError(f"la exclusión del corpus debe ser relativa y sin '..': {p!r}")
            out.append(p)
        return list(dict.fromkeys(out))

    @field_validator("architecture")
    @classmethod
    def _arch(cls, v: str) -> str:
        if v not in ARCHITECTURES:
            raise ValueError(f"arquitectura desconocida: {v} (usa {', '.join(ARCHITECTURES)})")
        return v

    @model_validator(mode="after")
    def _unique_components(self):
        names = [c.name for c in self.components]
        if len(names) != len(set(names)):
            raise ValueError(f"nombres de componente repetidos: {names}")
        if self.workspace.isolation == "in_place" and self.permissions.git == "push_branch":
            raise ValueError("push_branch necesita aislamiento 'worktree' o 'multi_repo' (no se publica desde la copia "
                             "de trabajo del usuario)")
        if self.workspace.isolation == "multi_repo" and not any(c.repo for c in self.components):
            raise ValueError("multi_repo requiere al menos un componente marcado como repo")
        if self.adr.primary and self.adr.primary not in [c.name for c in self.components if c.repo]:
            raise ValueError(f"adr.primary debe ser un componente con repo propio: {self.adr.primary!r}")
        unknown = [n for n in self.design.components if n not in names]
        if unknown:
            raise ValueError(f"design.components no existen en el perfil: {unknown}")
        src = self.design.source
        inside = [c.name for c in self.components if src and (c.path == src or c.path.startswith(src + "/"))]
        if inside:
            raise ValueError(f"el diseño de referencia no se construye: quita del perfil los componentes {inside}")
        return self

    @property
    def root_path(self) -> Path:
        return Path(self.root)

    def all_commands(self) -> list[str]:
        return list(dict.fromkeys(cmd for c in self.components for _, cmd in c.commands.items()))


def save(profile: ProjectProfile, path: Path | None = None) -> Path:
    path = path or paths.profile_path(profile.slug)
    path.parent.mkdir(parents=True, exist_ok=True)
    data = profile.model_dump(mode="json", exclude_none=True)
    path.write_text("# Perfil generado por `orq init`. Edítalo o vuelve a correr `orq init --force`.\n" + tomli_w.dumps(data),
                    encoding="utf-8")
    return path


def load(path: Path) -> ProjectProfile:
    try:
        with open(path, "rb") as f:
            return ProjectProfile.model_validate(tomllib.load(f))
    except FileNotFoundError as e:
        raise ConfigError(f"no existe el perfil {path}; corre `orq init`") from e
    except (tomllib.TOMLDecodeError, ValidationError) as e:
        raise ConfigError(f"perfil inválido {path}: {e}") from e


def load_slug(slug: str) -> ProjectProfile:
    return load(paths.profile_path(slug))


def list_profiles() -> list[ProjectProfile]:
    out = []
    for p in sorted(paths.projects_dir().glob("*.toml")):
        try:
            out.append(load(p))
        except ConfigError:
            continue
    return out


def resolve(slug: str | None, cwd: Path | None = None) -> ProjectProfile:
    """Proyecto explícito; si no, el que contiene `cwd`; si no, el único registrado."""
    if slug:
        return load_slug(slug)
    profiles = list_profiles()
    cwd = (cwd or Path.cwd()).resolve()
    inside = [p for p in profiles if cwd == p.root_path or p.root_path in cwd.parents]
    if inside:
        return max(inside, key=lambda p: len(p.root))
    if len(profiles) == 1:
        return profiles[0]
    if not profiles:
        raise ConfigError("no hay proyectos configurados: corre `orq init <ruta>`")
    raise ConfigError("hay varios proyectos; indica --project (" + ", ".join(p.slug for p in profiles) + ")")

"""Ubicaciones del orquestador. Nada de esto vive dentro de los proyectos que se orquestan."""
from __future__ import annotations

import os
from pathlib import Path

HOME_ENV = "ORQ_HOME"
ADR_ENV = "ORQ_ADR_DIR"
REPO_ROOT = Path(__file__).resolve().parents[2]


def home() -> Path:
    if os.environ.get(HOME_ENV):
        base = Path(os.environ[HOME_ENV])
    elif os.name == "nt" and os.environ.get("LOCALAPPDATA"):
        base = Path(os.environ["LOCALAPPDATA"]) / "orq"
    else:
        base = Path.home() / ".local" / "share" / "orq"
    base.mkdir(parents=True, exist_ok=True)
    return base


def projects_dir() -> Path:
    p = home() / "projects"
    p.mkdir(parents=True, exist_ok=True)
    return p


def profile_path(slug: str) -> Path:
    return projects_dir() / f"{slug}.toml"


def domain_db() -> Path:
    return home() / "orq.db"


def checkpoints_db() -> Path:
    return home() / "checkpoints.sqlite"


def worktrees_dir(slug: str) -> Path:
    p = home() / "wt" / slug
    p.mkdir(parents=True, exist_ok=True)
    return p


def index_dir(slug: str) -> Path:
    """Índice Lucene del proyecto (ADR 0017). Uno por proyecto, no uno por worktree."""
    p = home() / "index" / slug
    p.mkdir(parents=True, exist_ok=True)
    return p


def code_graph_dir(slug: str) -> Path:
    """Grafo Graphify del proyecto (ADR 0018). Uno por proyecto, no uno por worktree."""
    p = home() / "code-graph" / slug
    p.mkdir(parents=True, exist_ok=True)
    return p


def graphify_tool_dir() -> Path:
    """Venv e instalación de Graphify del orquestador (no el del usuario)."""
    p = home() / "tools" / "graphify"
    p.mkdir(parents=True, exist_ok=True)
    return p


def evidence_dir(slug: str) -> Path:
    """Reporte de evidencia de cada tarea (ADR 0019): fuera del proyecto, como todo lo del orquestador."""
    p = home() / "evidence" / slug
    p.mkdir(parents=True, exist_ok=True)
    return p


def logs_dir() -> Path:
    p = home() / "logs"
    p.mkdir(parents=True, exist_ok=True)
    return p


def orchestrator_adr_dir() -> Path:
    """ADR del diseño del propio orquestador: viven en ESTE repo."""
    return Path(os.environ[ADR_ENV]) if os.environ.get(ADR_ENV) else REPO_ROOT / "docs" / "adr"


def project_adr_dir(slug: str) -> Path:
    """Decisiones que el orquestador toma al trabajar en un proyecto: datos del orquestador, nunca dentro del proyecto."""
    p = home() / "adr" / slug
    p.mkdir(parents=True, exist_ok=True)
    return p

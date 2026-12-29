"""Dueño de cada archivo del plan. El dueño se deduce de la ruta, sin stacks fijos:

  infraestructura (Docker, CI, k8s, Terraform, infra/) -> devops
  e2e/ o *.e2e.* / *.cy.*                              -> e2e
  pruebas (tests/, *.spec.*, *.test.*, test_*.py, …)   -> tester
  todo lo demás                                        -> implementer

Cada agente de escritura solo puede cambiar archivos de su dueño. Lo verifica el orquestador después del run.
"""
from __future__ import annotations

from .permissions import matches

IMPLEMENTER, TESTER, E2E, DEVOPS = "implementer", "tester", "e2e", "devops"
WRITERS = (IMPLEMENTER, TESTER, E2E, DEVOPS)

INFRA_PATTERNS = ("Dockerfile", "Dockerfile.*", "docker-compose*.yml", "docker-compose*.yaml", "compose*.yml",
                  "compose*.yaml", "docker/**", "entrypoint.sh", "Jenkinsfile", ".github/workflows/**", "amplify.yml",
                  "infra/**", "k8s/**", "helm/**", "**/*.tf", "terraform/**")
UI_KINDS = {"frontend", "web", "ui", "movil", "mobile"}
UI_ARCHITECTURES = {"microfrontends", "fullstack", "movil"}


def _norm(path: str) -> str:
    p = path.replace("\\", "/")
    while p.startswith("./"):
        p = p[2:]
    return p


def is_infra(path: str) -> bool:
    return matches(_norm(path), list(INFRA_PATTERNS))


def is_e2e(path: str) -> bool:
    p = _norm(path)
    name = p.rsplit("/", 1)[-1]
    return p.startswith("e2e/") or "/e2e/" in p or ".e2e." in name or ".cy." in name


def is_test(path: str) -> bool:
    p = _norm(path)
    name = p.rsplit("/", 1)[-1]
    if "/tests/" in f"/{p}" or "/test/" in f"/{p}" or "/__tests__/" in f"/{p}":
        return True
    return (name.startswith("test_") or name.endswith("_test.py") or name == "tests.py"
            or ".spec." in name or ".test." in name)


SUPPORT_DIRS = ("__mocks__", "__snapshots__", "__fixtures__", "fixtures", "testdata", "test-data",
                "androidTest", "cypress/support")
SUPPORT_NAMES = ("conftest.py", "setupTests.*", "setup-tests.*", "test-utils.*", "test_utils.*", "testutils.*",
                 "jest.config.*", "jest.setup.*", "vitest.config.*", "vitest.setup.*", "playwright.config.*",
                 "karma.conf.*", "pytest.ini", "*Tests.java", "*Test.java", "*Tests.kt", "*Test.kt", "*Tests.cs", "*IT.java")


def is_test_support(path: str) -> bool:
    """Soporte de pruebas que no se nombra como prueba: mocks, fixtures, snapshots, setup y configuración del runner."""
    p = _norm(path)
    name = p.rsplit("/", 1)[-1]
    if any(f"/{d}/" in f"/{p}" for d in SUPPORT_DIRS):
        return True
    return matches(name, list(SUPPORT_NAMES))


def owner_of(path: str) -> str:
    if is_infra(path):
        return DEVOPS
    if is_e2e(path):
        return E2E
    if is_test(path) or is_test_support(path):
        return TESTER
    return IMPLEMENTER


def split(files: list[str]) -> dict[str, list[str]]:
    out: dict[str, list[str]] = {r: [] for r in WRITERS}
    for f in files:
        out[owner_of(f)].append(f)
    return out


def needs_ux(profile) -> bool:
    """El validador de UX solo corre cuando el proyecto tiene interfaz."""
    return profile.architecture in UI_ARCHITECTURES or any(c.kind in UI_KINDS for c in profile.components)

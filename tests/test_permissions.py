from pathlib import Path

from orquestador.permissions import check_changes, command_allowed, grant_for, matches
from orquestador.profile import Permissions, ProjectProfile


def test_matches_gitignore_style():
    assert matches("src/a/.env", [".env"])
    assert matches(".env.local", [".env.*"])
    assert matches("x/y/key.pem", ["**/*.pem"])
    assert matches("src/app/main.ts", ["src/**"])
    assert not matches("lib/app.ts", ["src/**"])
    assert matches(".github/workflows/ci.yml", [".github/workflows/**"])


def test_check_changes():
    perms = Permissions(write_paths=["src/**"], protected_paths=["**/package-lock.json"], secret_paths=[".env"])
    out = check_changes(perms, ["src/a.ts", "package-lock.json", ".env", "docs/x.md"])
    assert out == ["package-lock.json: ruta protegida", ".env: ruta secreta", "docs/x.md: fuera de las rutas de escritura"]


def test_commands_exact_vs_prefix():
    exact = Permissions(allowed_commands=["npm test"])
    assert command_allowed(exact, "npm test") and not command_allowed(exact, "npm test -- --watch")
    loose = Permissions(allowed_commands=["npm test"], command_prefixes=True)
    assert command_allowed(loose, "npm test -- --watch")
    assert not command_allowed(Permissions(allowed_commands=["git status"]), "git status")


def test_grants_per_role():
    p = ProjectProfile(name="x", slug="x", root=str(Path.cwd()), architecture="otro",
                       permissions=Permissions(allowed_commands=["make"], secret_paths=[".env"], network=False))
    assert grant_for("reviewer", p).context_only
    planner = grant_for("planner", p)
    assert "Edit" not in planner.tools and "Bash" not in planner.tools and "Read(./.env)" in planner.disallowed
    impl = grant_for("implementer", p)
    assert {"Edit", "Write", "Bash"} <= set(impl.tools)
    assert "Bash(make)" in impl.allowed and "Bash(git:*)" in impl.disallowed

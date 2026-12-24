from pathlib import Path

from orquestador.permissions import check_changes, command_allowed, commands_for, grant_for, matches
from orquestador.profile import Commands, Component, Permissions, ProjectProfile
from orquestador.prompts import project_context, system_prompt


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
    assert grant_for("security", p).context_only
    planner = grant_for("planner", p)
    assert "Edit" not in planner.tools and "Bash" not in planner.tools and "Read(./.env)" in planner.disallowed
    impl = grant_for("implementer", p)
    tester = grant_for("tester", p)
    assert {"Edit", "Write", "Bash"} <= set(impl.tools)
    assert "Edit" in impl.allowed and "Bash" in impl.allowed
    assert "Edit" in tester.allowed and "Bash" in tester.allowed
    assert "Edit(./.**)" not in impl.allowed
    assert "Bash(make)" in impl.allowed and "Bash(git:*)" in impl.disallowed and "Bash(git *)" in impl.disallowed


def test_grant_scopes_npm_to_each_component_instead_of_the_bare_command():
    p = ProjectProfile(
        name="app", slug="app", root=str(Path.cwd()), architecture="fullstack",
        components=[
            Component(name="backend", path="backend", package_manager="npm", commands=Commands(test="npm test", build="npm run build")),
            Component(name="frontend", path="frontend", package_manager="pnpm", commands=Commands(test="pnpm test")),
        ],
        permissions=Permissions(allowed_commands=["npm test", "npm run build", "pnpm test", "npm --prefix backend test"]))
    allowed = grant_for("implementer", p).allowed
    assert "Bash(npm test)" not in allowed and "Bash(pnpm test)" not in allowed
    assert "Bash(npm --prefix backend test)" in allowed
    assert "Bash(npm --prefix backend run build)" in allowed
    assert "Bash(pnpm --dir frontend test)" in allowed
    assert "Bash(npm --prefix backend --prefix backend test)" not in allowed
    tester = grant_for("tester", p).allowed
    assert "Bash(npm --prefix backend run build)" in tester
    assert "Bash(npm --prefix backend test)" not in tester
    assert "Bash(pnpm --dir frontend test)" not in tester
    assert "Bash(npm --prefix backend test)" in grant_for("tester", p).disallowed
    assert commands_for("e2e", p) == ["npm --prefix backend run build"]
    assert "suite de pruebas" in system_prompt("tester", p)
    assert "`npm --prefix backend test`" not in system_prompt("tester", p)
    text = project_context(p)
    assert "`npm --prefix backend test`" in text and "`pnpm --dir frontend test`" in text


def test_writers_must_run_commands_literally_and_not_invent_variants():
    p = ProjectProfile(name="app", slug="app", root=str(Path.cwd()), architecture="fullstack",
                       permissions=Permissions(allowed_commands=["npm test"]))
    for role in ("implementer", "tester", "e2e", "devops"):
        text = system_prompt(role, p)
        assert "Edit, Write y Bash" in text and "No ejecutes git" in text
    assert "Edit, Write y Bash" not in system_prompt("planner", p)
    assert "no pruebes variantes" not in system_prompt("reviewer", p)
    assert "REVISOR DE SEGURIDAD" in system_prompt("security", p)
    assert "Edit, Write y Bash" not in system_prompt("security", p)
    loose = p.model_copy(update={"permissions": Permissions(allowed_commands=["npm test"], command_prefixes=True)})
    assert "no pruebes variantes" not in system_prompt("e2e", loose)

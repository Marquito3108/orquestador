"""Permisos: perfiles base, traducción a herramientas del agente y verificación del diff.

Dos capas independientes: (1) el runner solo concede las herramientas/rutas/comandos del perfil; (2) tras cada paso con
escritura el orquestador revisa los archivos cambiados contra el perfil y detiene la tarea si algo se salió.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path

from .detect import SECRET_DEFAULTS, Detection
from .profile import Gates, Permissions, ProjectProfile

ALWAYS_PROTECTED = [".git/**", "**/.git/**", "**/node_modules/**"]
CI_PATHS = [".github/workflows/**", ".gitlab-ci.yml", "Jenkinsfile", "**/Jenkinsfile", "azure-pipelines.yml"]
DENIED_COMMANDS = ["git", "rm -rf", "del /s", "format", "shutdown", "curl", "wget", "ssh", "scp"]
PROFILE_HELP = {
    "estricto": "Modos verify y supervised. Comandos exactos. Manifiestos, lockfiles y CI protegidos. Commits solo locales.",
    "equilibrado": "Los tres modos (verify, supervised, full). Comandos exactos. Lockfiles y CI protegidos. "
                   "Commits solo locales.",
    "autonomo": "Los tres modos; full además publica la rama orq/<tarea>. Comandos con argumentos. Red permitida. "
                "Solo .git y secretos protegidos.",
}


def defaults(profile: str, det: Detection, commands: list[str]) -> tuple[Permissions, Gates]:
    secrets = list(dict.fromkeys(SECRET_DEFAULTS + [h for h in det.secret_hints if not h.startswith(".env")]))
    if any("spring-boot" in c.frameworks for c in det.components):
        secrets += ["**/application-*.yml", "**/application-*.yaml", "**/application-*.properties"]
    lock = [f"**/{p.rsplit('/', 1)[-1]}" for p in det.lockfiles]
    manifests = [f"**/{p.rsplit('/', 1)[-1]}" for p in det.manifests]
    push = "push_branch" if det.is_git and det.remote else "local_commit"
    git = "local_commit" if det.is_git else "none"
    if profile == "estricto":
        perms = Permissions(profile=profile, protected_paths=_u(ALWAYS_PROTECTED + manifests + lock + CI_PATHS),
                            secret_paths=secrets, allowed_commands=commands, git=git, modes=["verify", "supervised"])
        gates = Gates(max_retries=2, max_auto_tasks=0)
    elif profile == "autonomo":
        perms = Permissions(profile=profile, protected_paths=_u(ALWAYS_PROTECTED), secret_paths=secrets,
                            allowed_commands=commands, command_prefixes=True, network=True,
                            git=push if det.is_git else "none", modes=["verify", "supervised", "full"])
        gates = Gates(max_retries=3, max_auto_tasks=20)
    else:
        perms = Permissions(profile="equilibrado", protected_paths=_u(ALWAYS_PROTECTED + lock + CI_PATHS),
                            secret_paths=secrets, allowed_commands=commands, git=git,
                            modes=["verify", "supervised", "full"])
        gates = Gates(max_retries=2, max_auto_tasks=10)
    return perms, gates


def _u(items: list[str]) -> list[str]:
    return list(dict.fromkeys(items))


# ---------------------------------------------------------------- coincidencia de rutas (estilo gitignore simplificado)

@lru_cache(maxsize=1024)
def _rx(pattern: str) -> re.Pattern:
    p = pattern.replace("\\", "/").removeprefix("./")
    out, i = "", 0
    while i < len(p):
        if p.startswith("**/", i):
            out += "(?:.*/)?"; i += 3
        elif p.startswith("**", i):
            out += ".*"; i += 2
        elif p[i] == "*":
            out += "[^/]*"; i += 1
        elif p[i] == "?":
            out += "[^/]"; i += 1
        else:
            out += re.escape(p[i]); i += 1
    if "/" not in p.rstrip("/"):  # patrón sin carpeta: aplica en cualquier nivel (como .gitignore)
        out = "(?:.*/)?" + out
    return re.compile(out + "(?:/.*)?$", re.IGNORECASE)


def matches(path: str, patterns: list[str]) -> bool:
    path = path.replace("\\", "/").removeprefix("./")
    return any(_rx(p).match(path) for p in patterns)


def check_changes(perms: Permissions, changed: list[str]) -> list[str]:
    """Motivos por los que los archivos cambiados violan el perfil (vacío = todo en regla)."""
    out = []
    for f in changed:
        if matches(f, perms.secret_paths):
            out.append(f"{f}: ruta secreta")
        elif matches(f, perms.protected_paths):
            out.append(f"{f}: ruta protegida")
        elif not matches(f, perms.write_paths):
            out.append(f"{f}: fuera de las rutas de escritura")
    return out


# El agente corre en la raíz del worktree. Un `npm test` pelado mira el paquete de la raíz, no el del componente.
_MANAGER_FLAG = {"npm": "--prefix", "pnpm": "--dir", "yarn": "--cwd", "bun": "--cwd"}


def scope_command(cmd: str, path: str, manager: str | None = None) -> str | None:
    """Ancla un comando de gestor a la ruta del componente. None si el comando no es de ese gestor."""
    parts = cmd.split()
    if not parts:
        return None
    pm = (manager or parts[0]).lower()
    if pm not in _MANAGER_FLAG or parts[0] != pm:
        return None
    path = path.replace("\\", "/").strip("/") or "."
    if path == "." or _MANAGER_FLAG[pm] in parts:
        return " ".join(parts)
    return " ".join([pm, _MANAGER_FLAG[pm], path, *parts[1:]])


SUITE_ROLES = ("tester", "e2e")


def _norm_cmd(cmd: str) -> str:
    return " ".join(cmd.split())


def suite_commands(profile: ProjectProfile) -> list[str]:
    """Comandos `test` y `e2e` del perfil, y su forma anclada a cada componente. El orquestador los corre en checks
    (ADR 0030 y 0020)."""
    out: list[str] = []
    for comp in profile.components:
        for cmd in (comp.commands.test, comp.commands.e2e):
            if not cmd:
                continue
            out.append(_norm_cmd(cmd))
            scoped = scope_command(cmd, comp.path, comp.package_manager)
            if scoped:
                out.append(_norm_cmd(scoped))
    return list(dict.fromkeys(out))


def _is_suite(cmd: str, suite: list[str], prefixes: bool) -> bool:
    c = _norm_cmd(cmd)
    if c in suite:
        return True
    return prefixes and any(c.startswith(s + " ") for s in suite)


def agent_commands(profile: ProjectProfile) -> list[str]:
    """Comandos que el agente puede ejecutar: los del perfil, y en cada componente que no es la raíz la forma
    `npm --prefix <ruta> ...` (o el flag de su gestor) en vez del comando pelado."""
    perms = profile.permissions
    base = [" ".join(c.split()) for c in perms.allowed_commands if command_allowed(perms, c)]
    subs = [c for c in profile.components if c.path not in (".", "")]
    if not subs:
        return base
    has_root = any(c.path in (".", "") for c in profile.components)
    out: list[str] = []
    for cmd in base:
        pm = cmd.split()[0]
        already = pm in _MANAGER_FLAG and _MANAGER_FLAG[pm] in cmd.split()
        if already or pm not in _MANAGER_FLAG or has_root:
            out.append(cmd)
        if pm in _MANAGER_FLAG and not already:
            for comp in subs:
                mgr = (comp.package_manager or pm).lower()
                own = {" ".join(v.split()) for _, v in comp.commands.items()}
                if mgr == pm or cmd in own:
                    scoped = scope_command(cmd, comp.path, pm)
                    if scoped:
                        out.append(scoped)
    return list(dict.fromkeys(out))


def commands_for(role: str, profile: ProjectProfile) -> list[str]:
    """El tester y el e2e compilan. La suite la corre el orquestador, con su propio tope."""
    cmds = agent_commands(profile)
    if role not in SUITE_ROLES:
        return cmds
    suite = suite_commands(profile)
    return [c for c in cmds if not _is_suite(c, suite, profile.permissions.command_prefixes)]


def command_allowed(perms: Permissions, cmd: str) -> bool:
    c = " ".join(cmd.split())
    if any(c == d or c.startswith(d + " ") for d in DENIED_COMMANDS):
        return False
    allowed = [" ".join(a.split()) for a in perms.allowed_commands]
    return c in allowed or (perms.command_prefixes and any(c.startswith(a + " ") for a in allowed))


# ---------------------------------------------------------------- traducción a herramientas de Claude Code

@dataclass
class ToolGrant:
    tools: list[str] = field(default_factory=list)
    allowed: list[str] = field(default_factory=list)
    disallowed: list[str] = field(default_factory=list)
    dirs: list[str] = field(default_factory=list)  # carpetas fuera del worktree que el agente puede leer, nunca escribir

    @property
    def context_only(self) -> bool:
        return not self.tools


def _scoped(tool: str, pattern: str) -> str:
    """Regla de Claude. `**` es el tool a secas: `Edit(./.**)` no coincide con ninguna ruta y dontAsk lo niega."""
    p = pattern.replace("\\", "/").strip()
    if p in {"**", "**/*", "*", ".", "./", "./**", "./*"}:
        return tool
    if p.startswith(("./", "/", "~")):
        return f"{tool}({p})"
    return f"{tool}(./{p})"


def _absolute(path: Path) -> str:
    """Ruta absoluta como la escriben las reglas de Claude: `//c/ruta` en Windows, `//ruta` en lo demás."""
    p = path.resolve().as_posix()
    return f"//{p[0].lower()}{p[2:]}" if re.match(r"^[A-Za-z]:", p) else f"/{p}"


def with_dirs(grant: ToolGrant, dirs: list[Path]) -> ToolGrant:
    """El mismo permiso más carpetas de solo lectura fuera del worktree."""
    rules = [_absolute(d) + "/**" for d in dirs]
    return ToolGrant(tools=grant.tools, dirs=[str(d.resolve()) for d in dirs],
                     allowed=grant.allowed + [f"{t}({r})" for r in rules for t in ("Read", "Grep", "Glob")],
                     disallowed=grant.disallowed + [f"{t}({r})" for r in rules for t in ("Edit", "Write")])


def grant_for(role: str, profile: ProjectProfile) -> ToolGrant:
    perms = profile.permissions
    if role in ("reviewer", "security"):  # sin herramientas: el orquestador les da el diff y el contexto
        return ToolGrant()
    read = ["Read", "Grep", "Glob"]
    g = ToolGrant(tools=list(read),
                  allowed=[_scoped(t, p) for p in perms.read_paths for t in read],
                  disallowed=[_scoped(t, p) for p in perms.secret_paths for t in read])
    src = profile.design.source
    if src and not any(c == "." or c == src or c.startswith(src + "/") for c in profile.corpus):
        # El diseño se lee de la versión exportada (ADR 0040), no de la carpeta viva ni de su código.
        g.disallowed += [_scoped(t, f"{src}/**") for t in read]
    if perms.network:
        g.tools += ["WebFetch", "WebSearch"]
        g.allowed += ["WebFetch", "WebSearch"]
    if role in ("implementer", "tester", "e2e", "devops"):
        # Edit y Bash van por nombre: una regla con ruta rota (o un Bash que no es el comando
        # exacto del perfil) se niega entero bajo dontAsk y el agente no puede corregir.
        g.tools += ["Edit", "Write", "Bash"]
        g.allowed += ["Edit", "Write", "Bash"]
        g.allowed += [_scoped(t, p) for p in perms.write_paths for t in ("Edit", "Write")]
        g.disallowed += [_scoped(t, p) for p in perms.protected_paths + perms.secret_paths for t in ("Edit", "Write")]
        cmds = commands_for(role, profile)
        if cmds:
            g.allowed += [f"Bash({c}:*)" if perms.command_prefixes else f"Bash({c})" for c in cmds]
        if role in SUITE_ROLES:
            for cmd in suite_commands(profile):
                g.disallowed += [f"Bash({cmd})", f"Bash({cmd} *)", f"Bash({cmd}:*)"]
        for denied in DENIED_COMMANDS:
            g.disallowed += [f"Bash({denied})", f"Bash({denied} *)", f"Bash({denied}:*)"]
    g.tools = list(dict.fromkeys(g.tools))
    g.allowed = list(dict.fromkeys(x for x in g.allowed if x))
    g.disallowed = list(dict.fromkeys(x for x in g.disallowed if x))
    return g

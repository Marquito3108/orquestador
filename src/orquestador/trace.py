"""Trazabilidad de specs y evidencia de cierre (ADR 0019).

Lo que aquí se decide es determinista: qué ids pide el requerimiento, cuáles no cubre el plan, qué ids citan las pruebas
y qué se puede afirmar al cerrar. Lo que juzga un agente (el revisor) se marca siempre como supuesto [S]; lo que el
orquestador comprobó por sí mismo (comandos, ids citados en archivos) se marca como verificado [V].
"""
from __future__ import annotations

import json
import os
import re
from collections import Counter
from datetime import datetime
from pathlib import Path

from . import classification, paths
from .detect import SECRET_DEFAULTS, SKIP_DIRS
from .permissions import matches
from .owners import is_e2e, is_test
from .profile import ProjectProfile

HOW = ("code", "test", "e2e", "out_of_scope")
TESTED = ("test", "e2e")
VERDICT_RANK = {"missing": 0, "partial": 1, "verified": 2}
MAX_TEST_FILE_CHARS = 400_000


_ID_TOKEN = re.compile(r"[A-Za-z][A-Za-z0-9_.]*(?:-[A-Za-z0-9_.]+)+")


def split_id(raw: str) -> tuple[str, str]:
    """Separa el id corto (`QC-1`) del texto que un planificador pegó detrás (`QC-1: RPC ... sin token`).

    Un id sin espacios o sin token reconocible vuelve igual y sin resto. Las pruebas citan el token corto, no la frase."""
    raw = raw.strip()
    head, _, rest = raw.partition(" ")
    token = head.rstrip(":.,;)—–-")
    if rest.strip() and _ID_TOKEN.fullmatch(token) and any(ch.isdigit() for ch in token):
        return token, rest.strip(" :—–-")
    return raw, ""


def ids_in(text: str, profile: ProjectProfile) -> list[str]:
    """Ids de spec en un texto, en orden de aparición y sin repetir. Las claves de Jira del proyecto no son specs."""
    pattern = profile.trace.pattern()
    if not pattern or not text:
        return []
    jira = {k.upper() for k in profile.jira.project_keys}
    found = (m.group(0).upper() for m in re.finditer(pattern, text, re.I))
    return list(dict.fromkeys(i for i in found if i.split("-", 1)[0] not in jira))


# ---------------------------------------------------------------- detección de prefijos (init)

ID_TOKEN = re.compile(r"\b([A-Z][A-Z0-9]{0,7})-(\d{1,5})\b")
NOT_SPEC = {"UTF", "ISO", "SHA", "MD", "RFC", "TLS", "SSL", "HTTP", "IPV", "CVE", "CWE", "OWASP", "ES", "EN", "PT", "UTC",
            "GMT", "COVID", "ECMA", "IEEE", "WCAG", "AES", "RSA", "X", "V"}
ACCEPTANCE_HINTS = ("AC", "CA", "ACC", "CRIT", "SC", "SCN", "TC", "CP")
TEXT_SUFFIXES = {".md", ".markdown", ".txt", ".rst", ".adoc", ".asciidoc", ".feature", ".yaml", ".yml", ".json"}
MAX_SCAN_FILES = 2_000
MAX_SCAN_CHARS = 300_000


def detect_prefixes(texts: list[str], exclude: list[str] = (), min_count: int = 3) -> list[str]:
    """Prefijos que una spec usa como ids (`REQ-12`, `AC-3`…): aparecen varias veces y con números distintos.
    Se excluyen normas y siglas conocidas (UTF-8, ISO-27001, CVE-…) y las claves de Jira."""
    seen: dict[str, set[str]] = {}
    count: Counter = Counter()
    skip = NOT_SPEC | {e.upper() for e in exclude}
    for text in texts:
        for m in ID_TOKEN.finditer(text):
            pre = m.group(1)
            if pre in skip:
                continue
            count[pre] += 1
            seen.setdefault(pre, set()).add(m.group(2))
    return [p for p, n in count.most_common() if n >= min_count and len(seen[p]) >= 2]


def acceptance_prefixes(prefixes: list[str]) -> list[str]:
    return [p for p in prefixes if p in ACCEPTANCE_HINTS]


def corpus_texts(root: Path, corpus: list[str]) -> list[str]:
    """Texto de los documentos declarados como corpus (sin secretos), para proponer prefijos en el init."""
    out: list[str] = []
    root = root.resolve()
    for raw in corpus:
        base = (root / raw).resolve()
        if not base.is_relative_to(root) or not base.exists():
            continue
        files = [base] if base.is_file() else sorted(p for p in base.rglob("*") if p.is_file())[:MAX_SCAN_FILES]
        for f in files:
            rel = f.relative_to(root).as_posix()
            if f.suffix.lower() not in TEXT_SUFFIXES or matches(rel, SECRET_DEFAULTS):
                continue
            try:
                out.append(f.read_text(encoding="utf-8", errors="ignore")[:MAX_SCAN_CHARS])
            except OSError:
                continue
    return out


def needs_test(trace_id: str, profile: ProjectProfile) -> bool:
    return any(trace_id.upper().startswith(p.upper() + "-") for p in profile.trace.test_prefixes)


def plan_gaps(requirement: str, plan: dict, profile: ProjectProfile) -> list[str]:
    """Lo que el plan deja sin cubrir: ids del requerimiento sin traza, criterios sin prueba y pruebas sin archivo."""
    if not profile.trace.enabled:
        return []
    traces = {t["id"].upper(): t for t in plan.get("traces", []) if t.get("id")}
    out = [f"{i}: el plan no dice cómo se cumple" for i in ids_in(requirement, profile) if i not in traces]
    files = plan.get("files", [])
    has_test = any(is_test(f) or is_e2e(f) for f in files)
    has_e2e = any(is_e2e(f) for f in files)
    for tid, t in traces.items():
        how = t.get("how")
        if how == "out_of_scope":
            continue
        if needs_test(tid, profile) and how not in TESTED:
            out.append(f"{tid}: es un criterio de aceptación y necesita una prueba (test o e2e), no `{how}`")
        elif how == "e2e" and not has_e2e:
            out.append(f"{tid}: se cubre con e2e pero el plan no lista archivos e2e")
        elif how == "test" and not has_test:
            out.append(f"{tid}: se cubre con prueba pero el plan no lista archivos de pruebas")
    return out


def out_of_scope(plan: dict) -> list[dict]:
    return [t for t in plan.get("traces", []) if t.get("how") == "out_of_scope"]


def _test_files(root: Path) -> list[str]:
    out = []
    for cur, dirs, files in os.walk(root):
        dirs[:] = [d for d in dirs if d not in SKIP_DIRS]
        for f in files:
            rel = (Path(cur) / f).relative_to(root).as_posix()
            if is_test(rel) or is_e2e(rel):
                out.append(rel)
    return out


def cited_in_tests(workdir: Path, trace_ids: list[str], changed: list[str]) -> dict[str, list[str]]:
    """Para cada id, las pruebas que lo citan. Primero mira las pruebas que cambió la tarea; luego las que ya existían."""
    wanted = {i.upper() for i in trace_ids}
    found: dict[str, list[str]] = {i: [] for i in wanted}
    needle = {i: split_id(i)[0].upper() for i in wanted}
    if not wanted:
        return found
    changed_tests = [f for f in changed if is_test(f) or is_e2e(f)]
    rest = [f for f in _test_files(workdir) if f not in changed_tests]
    for rel in changed_tests + rest:
        p = workdir / rel
        try:
            text = p.read_text(encoding="utf-8", errors="ignore")[:MAX_TEST_FILE_CHARS].upper()
        except OSError:
            continue
        for i in wanted:
            if re.search(rf"(?<![A-Z0-9]){re.escape(needle[i])}(?!\d)", text):
                found[i].append(rel)
    return found


def citation_check(profile: ProjectProfile, plan: dict, workdir: Path, changed: list[str]) -> dict | None:
    """Check sintético del orquestador: cada id que el plan cubre con prueba debe estar citado en una prueba."""
    if not profile.trace.enabled:
        return None
    tested = [t["id"].upper() for t in plan.get("traces", []) if t.get("how") in TESTED and t.get("id")]
    if not tested:
        return None
    found = cited_in_tests(workdir, tested, changed)
    missing = [i for i in tested if not found.get(i)]
    tail = ("Ningún archivo de prueba cita estos ids: " + ", ".join(missing) +
            ". Cada prueba nombra en su título el id que comprueba y lo afirma de verdad." if missing
            else "Todos los ids con prueba están citados.")
    return {"component": "orquestador", "kind": "trace", "cmd": "ids del plan citados en pruebas", "ok": not missing,
            "code": 0 if not missing else 1, "tail": tail, "advisory": False, "cited": found}


def merge_verdicts(parts: list[list[dict]]) -> dict[str, dict]:
    """El revisor ve el diff por partes: de cada id se queda el mejor veredicto que dio alguna parte."""
    best: dict[str, dict] = {}
    for verdicts in parts:
        for v in verdicts or []:
            tid = str(v.get("id", "")).upper()
            if not tid or v.get("verdict") not in VERDICT_RANK:
                continue
            if tid not in best or VERDICT_RANK[v["verdict"]] > VERDICT_RANK[best[tid]["verdict"]]:
                best[tid] = {"id": tid, "verdict": v["verdict"], "note": v.get("note", "")}
    return best


def missing_findings(plan: dict, verdicts: dict[str, dict], *, evidence_state: dict | None = None) -> list[dict]:
    """Un id en alcance que el revisor no ve implementado es un hallazgo major: la tarea no cierra así.

    Un `missing` causado solo por falta de ejecución (p. ej. e2e o captura sin correr) no se vuelve major aquí: queda
    sin verificar y visible al cierre sin abrir una vuelta de código (ADR 0041)."""
    out = []
    for t in plan.get("traces", []):
        tid = str(t.get("id", "")).upper()
        if not tid or t.get("how") == "out_of_scope":
            continue
        v = verdicts.get(tid)
        if v and v["verdict"] == "missing":
            if classification.is_unexecuted_trace_missing(t, v, evidence_state):
                continue
            cause = "test" if t.get("how") in TESTED else "code"
            out.append({"severity": "major", "file": tid, "cause": cause,
                        "message": f"{tid} no se ve cumplido en el diff. {v['note']}".strip()})
    return out


def unverified(plan: dict, verdicts: dict[str, dict]) -> list[str]:
    """Ids en alcance que el revisor no dio por `verified` (partial, missing o sin veredicto): sin eso no hay «hecho = sí»."""
    out = []
    for t in plan.get("traces", []):
        tid = str(t.get("id", "")).upper()
        if not tid or t.get("how") == "out_of_scope":
            continue
        v = (verdicts.get(tid) or {}).get("verdict")
        if v != "verified":
            out.append(f"{tid}: {v or 'sin veredicto'}")
    return out


# ---------------------------------------------------------------- reporte de evidencia

def _status(how: str, cited: list[str] | None, verdict: str | None, commands_ok: bool) -> str:
    if how == "out_of_scope":
        return "fuera de alcance"
    if not commands_ok:
        return "no"
    if how in TESTED and not cited:
        return "no"
    if verdict == "verified":
        return "sí"
    return "parcial"


def build_evidence(task: dict, state: dict) -> dict:
    plan = state.get("plan", {})
    checks = state.get("checks", [])
    blocking = [c for c in checks if not c.get("advisory")]
    commands_ok = all(c["ok"] for c in blocking)
    cited = next((c.get("cited", {}) for c in checks if c.get("kind") == "trace"), {})
    verdicts = state.get("review", {}).get("traces", {})
    rows = []
    for t in plan.get("traces", []):
        tid = str(t.get("id", "")).upper()
        how = t.get("how", "code")
        v = verdicts.get(tid, {})
        rows.append({"id": tid, "how": how, "detail": t.get("detail", ""), "cited": cited.get(tid, []),
                     "verdict": v.get("verdict"), "note": v.get("note", ""),
                     "status": _status(how, cited.get(tid), v.get("verdict"), commands_ok)})
    return {"task": task, "generated": datetime.now().isoformat(timespec="seconds"), "rows": rows,
            "gaps": state.get("trace_gaps", []),
            "checks": [{k: c.get(k) for k in ("component", "kind", "cmd", "ok", "advisory")} for c in checks],
            "commands_ok": commands_ok, "design": state.get("visual"),
            "pending_evidence": list(state.get("pending_evidence") or []),
            "pending_decisions": list(state.get("pending_decisions") or [])}


def render(ev: dict) -> str:
    t = ev["task"]
    lines = [f"# Evidencia · {t['id']}: {t['title']}", "",
             f"Proyecto {t['project']} · modo {t['mode']} · estado {t['status']} · {ev['generated']}", "",
             "[V] lo comprobó el orquestador (comandos que corrió, ids citados en archivos). "
             "[S] es el juicio de un agente (revisor).", "",
             "## Comandos", "", "| Componente | Tipo | Comando | Resultado |", "|---|---|---|---|"]
    for c in ev["checks"] or []:
        res = "ok" if c["ok"] else ("falló (consultivo)" if c.get("advisory") else "falló")
        lines.append(f"| {c['component']} | {c['kind']} | `{c['cmd']}` | {res} [V] |")
    if not ev["checks"]:
        lines.append("| - | - | sin comandos | - |")
    lines += ["", "## Trazabilidad", "", "| Id | Cómo | Prueba que lo cita [V] | Revisor [S] | Hecho |", "|---|---|---|---|---|"]
    for r in ev["rows"]:
        cited = ", ".join(f"`{f}`" for f in r["cited"][:3]) or ("-" if r["how"] not in TESTED else "ninguna")
        rev = (r["verdict"] or "sin veredicto") + (f": {r['note']}" if r["note"] else "")
        lines.append(f"| {r['id']} | {r['how']} | {cited} | {rev} | {r['status']} |")
    if not ev["rows"]:
        lines.append("| - | - | - | - | el plan no trazó ids |")
    if ev["gaps"]:
        lines += ["", "## Huecos del plan", ""] + [f"- {g}" for g in ev["gaps"]]
    d = ev.get("design")
    if d:
        lines += ["", f"## Diseño ({d['ref']})", ""]
        lines += [f"- {c['screen']}: {len(c['built'])} captura(s) comparada(s) con {', '.join(f'`{r}`' for r in c['reference'])} [V]"
                  for c in d["compared"]]
        lines += [f"- [{f['severity']}] {f['file']}: {f['message']} [S]" for f in d["findings"]]
        lines += [f"- Por la spec: {x} [S]" for x in d["by_spec"]] + [f"- Sin comparar: {x}" for x in d["pending"]]
    if ev.get("pending_evidence"):
        lines += ["", "## Evidencia pendiente", ""] + [f"- {x}" for x in ev["pending_evidence"]]
    if ev.get("pending_decisions"):
        lines += ["", "## Decisiones pendientes", ""] + [f"- {x}" for x in ev["pending_decisions"]]
    lines += ["", "«Hecho = sí» exige comandos en verde, la prueba citada (si el id pide prueba) y el veredicto `verified`."]
    return "\n".join(lines) + "\n"


def write_evidence(profile: ProjectProfile, task: dict, state: dict) -> Path:
    ev = build_evidence(task, state)
    d = paths.evidence_dir(profile.slug)
    (d / f"{task['id']}.json").write_text(json.dumps(ev, ensure_ascii=False, indent=2), encoding="utf-8")
    md = d / f"{task['id']}.md"
    md.write_text(render(ev), encoding="utf-8")
    return md

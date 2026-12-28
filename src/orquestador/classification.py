"""Clasificación de hallazgos y contraste con la evidencia que el orquestador sí ejecutó (ADR 0041)."""
from __future__ import annotations

import re

from .owners import is_e2e, is_test

FINDING_CAUSES = ("code", "test", "evidence", "decision")

# Mensajes que hablan específicamente de falta de ejecución en vivo (e2e, captura, axe, pila, comparación visual).
_MISSING_EXECUTION = re.compile(
    r"(?:"
    r"(?:e2e|prueba(?:s)?\s+e2e|suite\s+e2e|playwright|captura(?:s)?|screenshot(?:s)?|axe|pila(?:\s+local)?)"
    r"[^.\n]{0,80}(?:no\s+se\s+ejecut|nunca\s+se\s+ejecut|sin\s+ejecutar|no\s+corri|sin\s+correr|pendiente|"
    r"not\s+executed|never\s+ran|not\s+run|no\s+se\s+levant|sin\s+levantar)"
    r"|(?:no\s+hay|faltan?|sin)\s+(?:evidencia\s+(?:visual|de\s+pila|renderizada)|captura(?:s)?|screenshot(?:s)?|"
    r"axe|comparaci[oó]n\s+(?:visual|con\s+el\s+prototipo)|e2e\s+ejecutada|ejecuci[oó]n\s+de\s+(?:la\s+)?e2e)"
    r"|(?:no\s+se\s+levant[oó]|nadie\s+levant[oó]|no\s+se\s+ejecut[oó]|nunca\s+se\s+ejecut[oó])\s+"
    r"(?:la\s+pila|el\s+backend|la\s+e2e|las\s+e2e|captura|axe)"
    r"|comparaci[oó]n\s+visual\s+(?:faltante|pendiente)"
    r")",
    re.I,
)

_MENTIONS_E2E_OR_STACK = re.compile(r"\b(?:e2e|playwright|pila(?:\s+local)?|backend\s+real|entorno|servidor)\b", re.I)
_MENTIONS_CAPTURE_OR_VISUAL = re.compile(r"\b(?:captura(?:s)?|screenshot(?:s)?|visual|prototipo|renderizad[ao]|viewport|360|1440)\b", re.I)
_MENTIONS_AXE = re.compile(r"\baxe\b", re.I)
_MENTIONS_LINT = re.compile(r"\blint\b", re.I)

# Señales de un defecto real en el código o en la prueba (no deben filtrarse como simple falta de ejecución).
_CONCRETE_DEFECT = re.compile(
    r"(?:"
    r"\btest\.skip\b|\bit\.skip\b|\bdescribe\.skip\b|\bpage\.evaluate\b"
    r"|solo\s+existen?\s+en\s+(?:el\s+)?css|ninguna\s+plantilla\s+(?:las?|los?)\s+usa"
    r"|no\s+(?:est[aá]n?\s+aplicad|se\s+aplica|las?\s+usa|los?\s+usa|aplica\s+en)"
    r"|solo\s+se\s+pinta|navegaci[oó]n\s+sin\s+salida|no\s+hay\s+forma\s+de\s+volver|sin\s+salida"
    r"|depende\s+de\s+[A-Z][\w.]*|permiso(?:s)?\s+(?:es\s+solo|por\s+rol|insuficiente)|cae\s+en\s+silencio|oculta\s+un\s+(?:posible\s+)?fallo"
    r"|cita\s+un\s+id\s+(?:que\s+no|sin\s+comprobar)|no\s+afirma|solo\s+lee\s+el\s+c[oó]digo\s+fuente"
    r"|no\s+valida|no\s+comprueba|error\s+interno|\b(?:400|401|403|404|500)\b"
    r"|inyecci[oó]n|vulnerabilidad|secreto|hardcodead|sin\s+autorizaci[oó]n|sin\s+autenticaci[oó]n"
    r"|no\s+(?:est[aá]|se\s+encuentra|hay|existe)\s+en\s+el\s+diff"
    r"|tolerancia\s+est[aá]\s+inventada|relaja\s+el\s+criterio|no\s+muestra\s+el\s+nombre|clases?\s+css"
    r")",
    re.I,
)


def evidence_summary(checks: list[dict], capture_evidence: dict | None, is_design: bool, plan: dict) -> dict:
    """Resumen objetivo de lo que el orquestador sí ejecutó antes de la revisión."""
    e2e_checks = [c for c in checks if c.get("kind") == "e2e"]
    e2e_attempted = bool(e2e_checks)
    e2e_ran = bool(e2e_checks) and all(c.get("ok") and c.get("executed") and not c.get("skipped") for c in e2e_checks)
    cap = capture_evidence or {}
    capture_ran = cap.get("status") == "ok" and bool(cap.get("built"))
    capture_unconfigured = cap.get("status") == "unconfigured"
    cited = next((c.get("cited", {}) for c in checks if c.get("kind") == "trace"), {})
    ran_kinds = {str(c.get("kind", "")) for c in checks if c.get("kind")}
    needs_e2e = is_design or any(t.get("how") == "e2e" for t in plan.get("traces", []))
    return {
        "e2e_ran": e2e_ran,
        "e2e_attempted": e2e_attempted,
        "needs_e2e": needs_e2e,
        "capture_ran": capture_ran,
        "capture_unconfigured": capture_unconfigured,
        "is_design": is_design,
        "visual_pending": is_design,
        "cited": cited,
        "ran_kinds": ran_kinds,
    }


def is_missing_execution_text(text: str) -> bool:
    return bool(_MISSING_EXECUTION.search(text or ""))


def has_concrete_defect_text(text: str) -> bool:
    return bool(_CONCRETE_DEFECT.search(text or ""))


def _default_cause(file_path: str) -> str:
    return "test" if file_path and (is_test(file_path) or is_e2e(file_path)) else "code"


def _matches_unexecuted_evidence(msg: str, ev: dict) -> bool:
    """True solo si el mensaje reclama algo que el orquestador sabe que NO corrió todavía."""
    if _MENTIONS_E2E_OR_STACK.search(msg) and not ev.get("e2e_ran"):
        return True
    if _MENTIONS_CAPTURE_OR_VISUAL.search(msg) and ev.get("is_design") and (
        not ev.get("capture_ran") or ev.get("visual_pending")
    ):
        return True
    if _MENTIONS_AXE.search(msg) and (not ev.get("e2e_ran") or (ev.get("is_design") and not ev.get("capture_ran"))):
        return True
    if _MENTIONS_LINT.search(msg) and "lint" not in (ev.get("ran_kinds") or set()):
        return True
    return False


def classify_finding(finding: dict, ev: dict) -> str:
    """Clasifica un hallazgo en `code`, `test`, `evidence` o `decision`, contrastando la etiqueta con los hechos."""
    file_path = str(finding.get("file", "")).strip()
    msg = str(finding.get("message", "")).strip()
    raw = str(finding.get("cause") or "").strip().lower()
    cause = raw if raw in FINDING_CAUSES else _default_cause(file_path)

    if cause == "decision":
        return "decision"

    concrete = has_concrete_defect_text(msg)
    missing_exec = is_missing_execution_text(msg)
    unexecuted = _matches_unexecuted_evidence(msg, ev)

    if cause == "evidence":
        # No confiar ciegamente en la etiqueta `evidence`: contrastar con lo que corrió.
        if concrete and not missing_exec:
            return _default_cause(file_path)
        if not unexecuted and not missing_exec:
            return _default_cause(file_path)
        # Si reclama específicamente e2e/captura pero ambos corrieron (y no es comparación visual), no es falta de evidencia.
        if _MENTIONS_E2E_OR_STACK.search(msg) and ev.get("e2e_ran") and not (
            _MENTIONS_CAPTURE_OR_VISUAL.search(msg) and ev.get("is_design") and not ev.get("capture_ran")
        ):
            return _default_cause(file_path)
        if not unexecuted:
            return _default_cause(file_path)
        return "evidence"

    # cause es `code` o `test`: solo reclasificar a `evidence` si es puramente falta de ejecución confirmada.
    if missing_exec and unexecuted and not concrete:
        return "evidence"
    return cause


def is_unexecuted_trace_missing(trace_entry: dict, verdict: dict, ev: dict | None) -> bool:
    """True si un `missing` del revisor solo se debe a falta de ejecución (e2e/captura no corrida), no a código faltante."""
    if not ev:
        return False
    tid = str(trace_entry.get("id", "")).upper()
    how = str(trace_entry.get("how", "code"))
    note = str(verdict.get("note", ""))
    if has_concrete_defect_text(note):
        return False
    if how == "e2e" and not ev.get("e2e_ran", True):
        cited = (ev.get("cited") or {}).get(tid)
        if cited or is_missing_execution_text(note):
            return True
    if is_missing_execution_text(note) and _matches_unexecuted_evidence(note, ev):
        return True
    return False

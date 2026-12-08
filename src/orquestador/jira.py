"""Jira Cloud (REST v3). El token se lee de la variable de entorno del perfil; nunca se guarda ni se registra.

Lo que el orquestador puede hacer en Jira lo decide `jira.write` del perfil: `read` (solo leer), `comment` (comentar el
resultado de la tarea) o `comment_transition` (además mover el ticket con `done_transition`).
"""
from __future__ import annotations

import base64
import json
import os
import re
import urllib.error
import urllib.request
from dataclasses import dataclass

from .errors import ConfigError, OrqError
from .profile import Jira

KEY = re.compile(r"^[A-Z][A-Z0-9_]+-\d+$")
MAX_TEXT = 30_000


@dataclass
class Issue:
    key: str
    summary: str
    status: str
    labels: list[str]
    description: str
    url: str

    def requirement(self) -> str:
        return (f"Ticket {self.key}: {self.summary}\n\n{self.description}".strip())[:MAX_TEXT]


def adf_to_text(node) -> str:
    """Atlassian Document Format → texto plano (párrafos, listas, encabezados, código)."""
    if node is None:
        return ""
    if isinstance(node, str):
        return node
    if isinstance(node, list):
        return "".join(adf_to_text(n) for n in node)
    t = node.get("type")
    if t == "text":
        return node.get("text", "")
    if t == "hardBreak":
        return "\n"
    inner = adf_to_text(node.get("content", []))
    if t in ("paragraph", "heading"):
        return inner.strip() + "\n\n"
    if t == "listItem":
        return "- " + inner.strip().replace("\n\n", "\n") + "\n"
    if t in ("bulletList", "orderedList"):
        return inner + "\n"
    if t == "codeBlock":
        return f"```\n{inner}\n```\n\n"
    return inner


def _adf(text: str) -> dict:
    return {"type": "doc", "version": 1,
            "content": [{"type": "paragraph", "content": [{"type": "text", "text": line}]}
                        for line in text.splitlines() if line.strip()]}


class JiraClient:
    def __init__(self, cfg: Jira, env: dict[str, str] | None = None):
        if not cfg.enabled:
            raise ConfigError("Jira no está habilitado en este proyecto (orq init --force para configurarlo)")
        env = os.environ if env is None else env
        token = env.get(cfg.token_env, "")
        if not token:
            raise ConfigError(f"falta el token de Jira en la variable de entorno {cfg.token_env}")
        self.cfg = cfg
        self.base = (cfg.base_url or f"https://{cfg.host}").rstrip("/")
        self._auth = "Basic " + base64.b64encode(f"{cfg.email}:{token}".encode()).decode()
        self._token = token

    def _req(self, method: str, path: str, body: dict | None = None) -> dict:
        req = urllib.request.Request(self.base + path, method=method,
                                     data=json.dumps(body).encode() if body is not None else None,
                                     headers={"Authorization": self._auth, "Accept": "application/json",
                                              "Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=20) as r:
                raw = r.read()
                return json.loads(raw) if raw else {}
        except urllib.error.HTTPError as e:
            msg = e.read().decode("utf-8", "replace").replace(self._token, "***")[:500]
            raise OrqError(f"Jira {method} {path} → {e.code}: {msg}") from e
        except urllib.error.URLError as e:
            raise OrqError(f"Jira no responde ({self.base}): {e.reason}") from e

    def myself(self) -> str:
        return self._req("GET", "/rest/api/3/myself").get("displayName", "?")

    def search(self, jql: str | None = None, max_results: int = 50) -> list[Issue]:
        data = self._req("POST", "/rest/api/3/search/jql",
                         {"jql": jql or self._inbox_jql(), "maxResults": max_results,
                          "fields": ["summary", "status", "labels", "description"]})
        return [self._issue(i) for i in data.get("issues", [])]

    def _inbox_jql(self) -> str:
        jql = self.cfg.jql
        if self.cfg.project_keys and "project" not in jql.lower():
            keys = ", ".join(self.cfg.project_keys)
            head, sep, order = jql.partition(" ORDER BY ")
            jql = f"project in ({keys}) AND ({head})" + (sep + order if sep else "")
        return jql

    def issue(self, key: str) -> Issue:
        if not KEY.match(key):
            raise OrqError(f"clave de Jira inválida: {key}")
        return self._issue(self._req("GET", f"/rest/api/3/issue/{key}?fields=summary,status,labels,description"))

    def _issue(self, raw: dict) -> Issue:
        f = raw.get("fields", {})
        return Issue(key=raw["key"], summary=f.get("summary", ""), status=(f.get("status") or {}).get("name", ""),
                     labels=f.get("labels", []), description=adf_to_text(f.get("description")).strip(),
                     url=f"https://{self.cfg.host}/browse/{raw['key']}")

    def comment(self, key: str, text: str) -> bool:
        if self.cfg.write == "read":
            return False
        self._req("POST", f"/rest/api/3/issue/{key}/comment", {"body": _adf(text)})
        return True

    def transition(self, key: str, name: str | None = None) -> bool:
        name = name or self.cfg.done_transition
        if self.cfg.write != "comment_transition" or not name:
            return False
        options = self._req("GET", f"/rest/api/3/issue/{key}/transitions").get("transitions", [])
        match = next((t for t in options if t.get("name", "").lower() == name.lower()), None)
        if not match:
            raise OrqError(f"{key}: no existe la transición {name!r} (hay: {', '.join(t.get('name', '') for t in options)})")
        self._req("POST", f"/rest/api/3/issue/{key}/transitions", {"transition": {"id": match["id"]}})
        return True

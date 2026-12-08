"""Servidor Jira mínimo (REST v3) para pruebas: issues en memoria, comentarios y transiciones registrados."""
import base64
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


class FakeJira:
    def __init__(self, token="tok", email="me@x.com"):
        self.auth = "Basic " + base64.b64encode(f"{email}:{token}".encode()).decode()
        self.issues = {}
        self.comments = []
        self.transitions = []
        self.searches = []
        fake = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def _send(self, code, body=None):
                raw = json.dumps(body or {}).encode()
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def _body(self):
                n = int(self.headers.get("Content-Length") or 0)
                return json.loads(self.rfile.read(n)) if n else {}

            def _ok(self):
                if self.headers.get("Authorization") != fake.auth:
                    self._send(401, {"errorMessages": ["no autorizado"]})
                    return False
                return True

            def do_GET(self):
                if not self._ok():
                    return
                path = self.path.split("?")[0]
                if path == "/rest/api/3/myself":
                    return self._send(200, {"displayName": "Marco"})
                parts = path.split("/")
                if path.startswith("/rest/api/3/issue/") and path.endswith("/transitions"):
                    return self._send(200, {"transitions": [{"id": "31", "name": "En revisión"}, {"id": "41", "name": "Hecho"}]})
                if path.startswith("/rest/api/3/issue/"):
                    key = parts[5]
                    return self._send(200, fake.issues[key]) if key in fake.issues else self._send(404, {})
                self._send(404, {})

            def do_POST(self):
                if not self._ok():
                    return
                path, body = self.path, self._body()
                if path == "/rest/api/3/search/jql":
                    fake.searches.append(body["jql"])
                    return self._send(200, {"issues": list(fake.issues.values())})
                key = path.split("/")[5] if path.startswith("/rest/api/3/issue/") else ""
                if path.endswith("/comment"):
                    fake.comments.append((key, body["body"]))
                    return self._send(201, {"id": "1"})
                if path.endswith("/transitions"):
                    fake.transitions.append((key, body["transition"]["id"]))
                    return self._send(204)
                self._send(404, {})

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.url = f"http://127.0.0.1:{self.server.server_port}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def add(self, key, summary, labels=(), text="Detalle del ticket"):
        self.issues[key] = {"key": key, "fields": {
            "summary": summary, "status": {"name": "Por hacer"}, "labels": list(labels),
            "description": {"type": "doc", "version": 1, "content": [
                {"type": "paragraph", "content": [{"type": "text", "text": text}]},
                {"type": "bulletList", "content": [{"type": "listItem", "content": [
                    {"type": "paragraph", "content": [{"type": "text", "text": "criterio 1"}]}]}]}]}}}

    def close(self):
        self.server.shutdown()

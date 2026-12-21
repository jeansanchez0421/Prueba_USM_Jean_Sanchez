#!/usr/bin/env python3
"""API mock tipo sistema académico. Solo biblioteca estándar. Datos FICTICIOS.

Características para evaluar la extracción:
  - Autenticación: POST /auth/token  -> token que EXPIRA (TOKEN_TTL, 300 s por defecto)
  - Paginación: ?page=1&page_size=200 (máx. 500)
  - Incremental: ?modificado_desde=2026-03-01T00:00:00
  - Límite de tasa: 429 + Retry-After si se excede RATE_LIMIT peticiones/minuto por token
  - Fallos intermitentes: 500 con probabilidad FAIL_RATE (0.03 por defecto)
Variables de entorno: DATA_DIR, PORT, TOKEN_TTL, RATE_LIMIT, FAIL_RATE, CLIENT_ID, CLIENT_SECRET
"""
import json, os, random, secrets, time, threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse, parse_qs

DATA_DIR = os.environ.get("DATA_DIR", os.path.join(os.path.dirname(__file__), "..", "data"))
PORT = int(os.environ.get("PORT", "8000"))
TOKEN_TTL = int(os.environ.get("TOKEN_TTL", "300"))
RATE_LIMIT = int(os.environ.get("RATE_LIMIT", "60"))
FAIL_RATE = float(os.environ.get("FAIL_RATE", "0.03"))
CLIENT_ID = os.environ.get("CLIENT_ID", "candidato")
CLIENT_SECRET = os.environ.get("CLIENT_SECRET", "secreto-ficticio-123")
RECURSOS = ["programas", "periodos", "asignaturas", "docentes", "estudiantes", "matriculas", "calificaciones"]

DATA = {}
for r in RECURSOS:
    with open(os.path.join(DATA_DIR, f"{r}.json"), encoding="utf-8") as f:
        DATA[r] = json.load(f)

tokens = {}          # token -> expira (epoch)
hits = {}            # token -> [timestamps]
lock = threading.Lock()


class H(BaseHTTPRequestHandler):
    def _send(self, code, obj, headers=None):
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        self.end_headers(); self.wfile.write(body)

    def log_message(self, *a):  # silencio
        pass

    def do_POST(self):
        if urlparse(self.path).path != "/auth/token":
            return self._send(404, {"error": "no encontrado"})
        n = int(self.headers.get("Content-Length", 0))
        try:
            b = json.loads(self.rfile.read(n) or b"{}")
        except Exception:
            return self._send(400, {"error": "JSON inválido"})
        if b.get("client_id") != CLIENT_ID or b.get("client_secret") != CLIENT_SECRET:
            return self._send(401, {"error": "credenciales inválidas"})
        t = secrets.token_urlsafe(24)
        with lock:
            tokens[t] = time.time() + TOKEN_TTL
        self._send(200, {"access_token": t, "token_type": "Bearer", "expires_in": TOKEN_TTL})

    def do_GET(self):
        u = urlparse(self.path); q = parse_qs(u.query)
        if u.path == "/health":
            return self._send(200, {"status": "ok"})
        auth = self.headers.get("Authorization", "")
        t = auth[7:] if auth.startswith("Bearer ") else ""
        now = time.time()
        with lock:
            exp = tokens.get(t)
            if not exp or exp < now:
                return self._send(401, {"error": "token inválido o expirado"})
            h = [x for x in hits.get(t, []) if x > now - 60]
            if len(h) >= RATE_LIMIT:
                hits[t] = h
                return self._send(429, {"error": "demasiadas peticiones"}, {"Retry-After": "5"})
            h.append(now); hits[t] = h
        if random.random() < FAIL_RATE:
            return self._send(500, {"error": "error interno simulado"})
        parts = [p for p in u.path.split("/") if p]
        if len(parts) != 3 or parts[:2] != ["api", "v1"] or parts[2] not in DATA:
            return self._send(404, {"error": "recurso no encontrado", "recursos": RECURSOS})
        filas = DATA[parts[2]]
        desde = q.get("modificado_desde", [None])[0]
        if desde:
            filas = [x for x in filas if (x.get("fecha_modificacion") or "") >= desde]
        try:
            page = max(1, int(q.get("page", ["1"])[0]))
            size = min(500, max(1, int(q.get("page_size", ["100"])[0])))
        except ValueError:
            return self._send(400, {"error": "parámetros de paginación inválidos"})
        total = len(filas)
        pages = max(1, -(-total // size))
        self._send(200, {"data": filas[(page - 1) * size: page * size], "page": page, "page_size": size,
                         "total": total, "total_pages": pages})


if __name__ == "__main__":
    print(f"API mock en http://0.0.0.0:{PORT}  (cliente: {CLIENT_ID})")
    ThreadingHTTPServer(("0.0.0.0", PORT), H).serve_forever()

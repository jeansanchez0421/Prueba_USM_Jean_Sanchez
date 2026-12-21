"""Pruebas del cliente HTTP con una sesión falsa (sin red): token, 429, backoff, 401 y paginación."""
import pytest
import requests

from src.extract import ApiClient, AuthError, ExtractionError


class Resp:
    def __init__(self, status, body=None, headers=None):
        self.status_code, self._body, self.headers, self.text = status, body or {}, headers or {}, str(body)

    def json(self):
        return self._body


class SesionFalsa:
    def __init__(self, respuestas_get, ttl=300):
        self.respuestas_get = list(respuestas_get)
        self.ttl = ttl
        self.posts = 0
        self.gets = []

    def post(self, url, json=None, timeout=None):
        self.posts += 1
        return Resp(200, {"access_token": f"tok{self.posts}", "expires_in": self.ttl})

    def get(self, url, params=None, headers=None, timeout=None):
        self.gets.append((params, headers["Authorization"]))
        r = self.respuestas_get.pop(0)
        if isinstance(r, Exception):
            raise r
        return r


class Reloj:
    def __init__(self):
        self.t = 0.0

    def __call__(self):
        return self.t


def cliente(sesion, reloj=None, esperas=None):
    reloj = reloj or Reloj()
    esperas = esperas if esperas is not None else []
    def dormir(s):
        esperas.append(s)
        reloj.t += s
    return ApiClient("http://api", "id", "secreto", session=sesion, sleep=dormir, clock=reloj,
                     backoff_base_s=1, backoff_max_s=8, rate_limit_per_min=1000)


def pagina(datos, page, total, pages):
    return Resp(200, {"data": datos, "page": page, "total": total, "total_pages": pages})


def test_429_respeta_retry_after():
    esperas = []
    s = SesionFalsa([Resp(429, headers={"Retry-After": "5"}), pagina([1], 1, 1, 1)])
    c = cliente(s, esperas=esperas)
    datos, meta = c.extraer_recurso("x")
    assert datos == [1] and c.stats.respuestas_429 == 1
    assert 5 <= esperas[0] <= 5.5


def test_500_reintenta_con_backoff_creciente():
    esperas = []
    s = SesionFalsa([Resp(500), Resp(500), Resp(500), pagina([1, 2], 1, 2, 1)])
    c = cliente(s, esperas=esperas)
    datos, _ = c.extraer_recurso("x")
    assert datos == [1, 2] and c.stats.reintentos_5xx_red == 3
    assert esperas[0] <= 1 and 1 <= esperas[1] <= 2 and 2 <= esperas[2] <= 4  # 2^n con jitter


def test_error_de_red_se_reintenta():
    s = SesionFalsa([requests.ConnectionError("caida"), pagina([1], 1, 1, 1)])
    assert cliente(s).extraer_recurso("x")[0] == [1]


def test_500_persistente_falla():
    s = SesionFalsa([Resp(500)] * 10)
    with pytest.raises(ExtractionError):
        cliente(s).extraer_recurso("x")


def test_401_reautentica():
    s = SesionFalsa([Resp(401), pagina([1], 1, 1, 1)])
    c = cliente(s)
    assert c.extraer_recurso("x")[0] == [1]
    assert s.posts == 2 and s.gets[1][1] == "Bearer tok2"


def test_renovacion_preventiva_de_token():
    reloj = Reloj()
    s = SesionFalsa([pagina([1], 1, 2, 2), pagina([2], 2, 2, 2)], ttl=300)
    c = cliente(s, reloj=reloj)
    c.get_json("/api/v1/x", {"page": 1})
    reloj.t = 280  # dentro del margen de 30 s antes de expirar
    c.get_json("/api/v1/x", {"page": 2})
    assert s.posts == 2 and s.gets[1][1] == "Bearer tok2"


def test_paginacion_completa_y_validada():
    s = SesionFalsa([pagina([1, 2], 1, 5, 3), pagina([3, 4], 2, 5, 3), pagina([5], 3, 5, 3)])
    datos, meta = cliente(s).extraer_recurso("x", page_size=2)
    assert datos == [1, 2, 3, 4, 5] and meta["paginas"] == 3
    assert [g[0]["page"] for g in s.gets] == [1, 2, 3]


def test_paginacion_incompleta_falla():
    s = SesionFalsa([pagina([1], 1, 3, 1)])
    with pytest.raises(ExtractionError):
        cliente(s).extraer_recurso("x")


def test_incremental_envia_modificado_desde():
    s = SesionFalsa([pagina([], 1, 0, 1)])
    cliente(s).extraer_recurso("x", modificado_desde="2026-03-01T00:00:00")
    assert s.gets[0][0]["modificado_desde"] == "2026-03-01T00:00:00"


def test_credenciales_invalidas_no_reintenta():
    class SesionAuthMala(SesionFalsa):
        def post(self, url, json=None, timeout=None):
            self.posts += 1
            return Resp(401, {"error": "credenciales inválidas"})
    s = SesionAuthMala([])
    with pytest.raises(AuthError):
        cliente(s).extraer_recurso("x")
    assert s.posts == 1


def test_throttle_preventivo():
    reloj, esperas = Reloj(), []
    s = SesionFalsa([pagina([1], 1, 1, 1)] * 3)
    c = cliente(s, reloj=reloj, esperas=esperas)
    c.rate_limit_per_min = 2
    for _ in range(3):
        c.get_json("/api/v1/x")
    assert esperas and esperas[0] > 59  # la 3.a petición espera a que se libere la ventana de 60 s

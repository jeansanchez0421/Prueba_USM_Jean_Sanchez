"""Extracción robusta desde la API académica (mock).

Comportamiento cubierto:
  - Autenticación Bearer con renovación automática antes de expirar (expires_in, margen configurable)
    y re-autenticación si el servidor responde 401 a mitad de la extracción.
  - Paginación (page_size=500) con validación de que se recibieron todas las filas anunciadas (total).
  - Límite de tasa: throttle preventivo en cliente (ventana deslizante de 60 s) y, si aun así llega
    un 429, espera el tiempo indicado en Retry-After.
  - Errores 5xx y de red: reintentos con exponential backoff + jitter.
  - Modo full e incremental (modificado_desde = watermark por recurso en data_lake/state/watermarks.json).
  - Idempotencia: ver bronze.py (snapshots sin cambios no se reescriben) y silver.py (última versión por clave).

Uso independiente:
    python -m src.extract --mode full
    python -m src.extract --mode incremental --resources matriculas calificaciones
"""
from __future__ import annotations

import argparse
import json
import logging
import random
import sys
import time
from collections import deque
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Deque, Dict, List, Optional, Tuple

import requests

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from src.config import (RECURSOS, Settings, ahora_utc, configurar_logging, escribir_json_atomico,  # noqa: E402
                        get_settings, nuevo_run_id)

LOG = logging.getLogger("extract")

REINTENTABLES = {500, 502, 503, 504}


class ExtractionError(RuntimeError):
    """Fallo no recuperable de extracción."""


class AuthError(ExtractionError):
    """Credenciales rechazadas (401 en /auth/token): no tiene sentido reintentar."""


@dataclass
class EstadisticasPeticion:
    peticiones: int = 0
    reintentos_5xx_red: int = 0
    respuestas_429: int = 0
    renovaciones_token: int = 0
    reautenticaciones_401: int = 0
    esperas_throttle_s: float = 0.0

    def como_dict(self) -> Dict[str, float]:
        return dict(self.__dict__)


@dataclass
class ApiClient:
    base_url: str
    client_id: str
    client_secret: str
    timeout_s: float = 30.0
    max_retries: int = 6
    max_429: int = 20
    backoff_base_s: float = 1.0
    backoff_max_s: float = 60.0
    rate_limit_per_min: int = 55
    token_margin_s: float = 30.0
    session: requests.Session = field(default_factory=requests.Session)
    sleep: Callable[[float], None] = time.sleep
    clock: Callable[[], float] = time.monotonic
    stats: EstadisticasPeticion = field(default_factory=EstadisticasPeticion)

    def __post_init__(self) -> None:
        self._token: Optional[str] = None
        self._expira_en: float = 0.0
        self._ventana: Deque[float] = deque()

    # ------------------------------------------------------------------ token
    def _backoff(self, intento: int) -> float:
        """Exponential backoff con 'equal jitter': mitad fija + mitad aleatoria."""
        techo = min(self.backoff_max_s, self.backoff_base_s * (2 ** intento))
        return techo / 2 + random.uniform(0, techo / 2)

    def _autenticar(self) -> None:
        url = f"{self.base_url}/auth/token"
        for intento in range(self.max_retries + 1):
            try:
                r = self.session.post(url, json={"client_id": self.client_id, "client_secret": self.client_secret},
                                      timeout=self.timeout_s)
            except (requests.ConnectionError, requests.Timeout) as exc:
                espera = self._backoff(intento)
                LOG.warning("Error de red autenticando; reintento", extra={"error": str(exc), "espera_s": round(espera, 2)})
                self.stats.reintentos_5xx_red += 1
                self.sleep(espera)
                continue
            if r.status_code == 200:
                cuerpo = r.json()
                self._token = cuerpo["access_token"]
                ttl = float(cuerpo.get("expires_in", 300))
                self._expira_en = self.clock() + ttl
                self.stats.renovaciones_token += 1
                LOG.info("Token obtenido", extra={"expires_in_s": ttl})
                return
            if r.status_code in (400, 401, 403):
                raise AuthError(f"Autenticación rechazada ({r.status_code}). Revisa CLIENT_ID / CLIENT_SECRET.")
            if r.status_code in REINTENTABLES or r.status_code == 429:
                espera = float(r.headers.get("Retry-After", 0)) or self._backoff(intento)
                self.stats.reintentos_5xx_red += 1
                self.sleep(espera)
                continue
            raise ExtractionError(f"Respuesta inesperada en /auth/token: {r.status_code}")
        raise ExtractionError("No fue posible autenticarse tras varios reintentos")

    def _asegurar_token(self) -> str:
        if self._token is None or self.clock() >= self._expira_en - self.token_margin_s:
            if self._token is not None:
                LOG.info("Token próximo a expirar; renovando de forma preventiva")
            self._autenticar()
        return self._token  # type: ignore[return-value]

    # --------------------------------------------------------------- throttle
    def _throttle(self) -> None:
        """Ventana deslizante: como máximo rate_limit_per_min peticiones en 60 s."""
        ahora = self.clock()
        while self._ventana and self._ventana[0] <= ahora - 60:
            self._ventana.popleft()
        if len(self._ventana) >= self.rate_limit_per_min:
            espera = self._ventana[0] + 60 - ahora + 0.05
            if espera > 0:
                LOG.info("Throttle preventivo de límite de tasa", extra={"espera_s": round(espera, 2)})
                self.stats.esperas_throttle_s += espera
                self.sleep(espera)
            ahora = self.clock()
            while self._ventana and self._ventana[0] <= ahora - 60:
                self._ventana.popleft()
        self._ventana.append(self.clock())

    # ------------------------------------------------------------------ GET
    def get_json(self, path: str, params: Optional[Dict] = None) -> Dict:
        url = f"{self.base_url}{path}"
        fallos, n429, n401 = 0, 0, 0
        while True:
            token = self._asegurar_token()
            self._throttle()
            self.stats.peticiones += 1
            try:
                r = self.session.get(url, params=params, headers={"Authorization": f"Bearer {token}"},
                                     timeout=self.timeout_s)
            except (requests.ConnectionError, requests.Timeout) as exc:
                fallos += 1
                if fallos > self.max_retries:
                    raise ExtractionError(f"Error de red persistente en {path}: {exc}") from exc
                espera = self._backoff(fallos - 1)
                self.stats.reintentos_5xx_red += 1
                LOG.warning("Error de red; reintentando", extra={"path": path, "params": params, "intento": fallos,
                                                                  "espera_s": round(espera, 2), "error": str(exc)})
                self.sleep(espera)
                continue

            if r.status_code == 200:
                return r.json()
            if r.status_code == 401:
                n401 += 1
                self.stats.reautenticaciones_401 += 1
                if n401 > 2:
                    raise AuthError(f"401 persistente en {path}")
                LOG.warning("401 en datos: token inválido/expirado, re-autenticando", extra={"path": path})
                self._token = None
                continue
            if r.status_code == 429:
                n429 += 1
                self.stats.respuestas_429 += 1
                if n429 > self.max_429:
                    raise ExtractionError(f"Demasiados 429 consecutivos en {path}")
                try:
                    retry_after = float(r.headers.get("Retry-After", "5"))
                except ValueError:
                    retry_after = 5.0
                espera = retry_after + random.uniform(0, 0.5)
                LOG.warning("429 recibido; respetando Retry-After", extra={"path": path, "retry_after_s": retry_after,
                                                                           "espera_s": round(espera, 2)})
                self.sleep(espera)
                continue
            if r.status_code in REINTENTABLES:
                fallos += 1
                if fallos > self.max_retries:
                    raise ExtractionError(f"{r.status_code} persistente en {path} tras {self.max_retries} reintentos")
                espera = self._backoff(fallos - 1)
                self.stats.reintentos_5xx_red += 1
                LOG.warning("Error de servidor; backoff exponencial", extra={
                    "path": path, "params": params, "status": r.status_code, "intento": fallos,
                    "espera_s": round(espera, 2)})
                self.sleep(espera)
                continue
            raise ExtractionError(f"Respuesta no recuperable {r.status_code} en {path}: {r.text[:200]}")

    # ------------------------------------------------------------- paginado
    def extraer_recurso(self, recurso: str, page_size: int = 500,
                        modificado_desde: Optional[str] = None) -> Tuple[List[Dict], Dict]:
        params: Dict = {"page": 1, "page_size": page_size}
        if modificado_desde:
            params["modificado_desde"] = modificado_desde
        registros: List[Dict] = []
        primera = self.get_json(f"/api/v1/{recurso}", params)
        total, paginas = int(primera["total"]), int(primera["total_pages"])
        registros.extend(primera["data"])
        for pagina in range(2, paginas + 1):
            cuerpo = self.get_json(f"/api/v1/{recurso}", {**params, "page": pagina})
            if int(cuerpo["total"]) != total:
                raise ExtractionError(f"El total de {recurso} cambió durante la paginación "
                                      f"({total} -> {cuerpo['total']}); reintentar la extracción")
            registros.extend(cuerpo["data"])
        if len(registros) != total:
            raise ExtractionError(f"{recurso}: se recibieron {len(registros)} filas pero la API anunció {total}")
        meta = {"recurso": recurso, "total_api": total, "paginas": paginas, "page_size": page_size,
                "modificado_desde": modificado_desde}
        LOG.info("Recurso extraído", extra={**meta, "filas": len(registros)})
        return registros, meta


# ---------------------------------------------------------------------------
# Watermarks (estado de cargas incrementales)
# ---------------------------------------------------------------------------
def ruta_watermarks(settings: Settings) -> Path:
    return settings.state_dir / "watermarks.json"


def leer_watermarks(settings: Settings) -> Dict[str, Dict]:
    ruta = ruta_watermarks(settings)
    if not ruta.exists():
        return {}
    return json.loads(ruta.read_text(encoding="utf-8"))


def actualizar_watermark(settings: Settings, recurso: str, registros: List[Dict], run_id: str) -> Optional[str]:
    """El watermark solo avanza (max) y se guarda después de persistir bronce."""
    fechas = [r.get("fecha_modificacion") for r in registros if r.get("fecha_modificacion")]
    if not fechas:
        return None
    wms = leer_watermarks(settings)
    anterior = wms.get(recurso, {}).get("fecha_modificacion_max")
    nuevo = max(fechas) if anterior is None else max(anterior, max(fechas))
    wms[recurso] = {"fecha_modificacion_max": nuevo, "actualizado_en": ahora_utc(), "run_id": run_id}
    escribir_json_atomico(ruta_watermarks(settings), wms)
    return nuevo


def construir_cliente(settings: Settings) -> ApiClient:
    return ApiClient(base_url=settings.api_base_url, client_id=settings.client_id,
                     client_secret=settings.client_secret, timeout_s=settings.request_timeout_s,
                     max_retries=settings.max_retries, backoff_base_s=settings.backoff_base_s,
                     backoff_max_s=settings.backoff_max_s, rate_limit_per_min=settings.rate_limit_per_min,
                     token_margin_s=settings.token_margin_s)


def ejecutar_extraccion(settings: Settings, run_id: str, modo: str,
                        recursos: Optional[List[str]] = None) -> Dict[str, Dict]:
    """Extrae cada recurso, lo persiste en bronce y avanza su watermark. Devuelve métricas por recurso."""
    from src import bronze  # import local para evitar ciclos

    if modo not in ("full", "incremental"):
        raise ValueError("modo debe ser 'full' o 'incremental'")
    cliente = construir_cliente(settings)
    wms = leer_watermarks(settings)
    resultado: Dict[str, Dict] = {}
    for recurso in recursos or RECURSOS:
        desde = None
        if modo == "incremental":
            desde = wms.get(recurso, {}).get("fecha_modificacion_max")
            if desde is None:
                LOG.warning("Sin watermark previo: se hace carga completa del recurso", extra={"recurso": recurso})
        t0 = time.monotonic()
        registros, meta = cliente.extraer_recurso(recurso, settings.page_size, desde)
        escrito = bronze.escribir_snapshot(settings, recurso, registros, run_id=run_id,
                                           modo="incremental" if desde else "full", meta=meta,
                                           fuente=f"{settings.api_base_url}/api/v1/{recurso}")
        wm = actualizar_watermark(settings, recurso, registros, run_id)
        resultado[recurso] = {"filas_extraidas": len(registros), "watermark": wm, "modificado_desde": desde,
                              "bronce": escrito, "duracion_s": round(time.monotonic() - t0, 1)}
    LOG.info("Extracción finalizada", extra={"estadisticas_http": cliente.stats.como_dict()})
    resultado["_http"] = cliente.stats.como_dict()
    return resultado


def main(argv: Optional[List[str]] = None) -> int:
    p = argparse.ArgumentParser(description="Extrae recursos de la API y los guarda en bronce.")
    p.add_argument("--mode", choices=["full", "incremental"], default="full")
    p.add_argument("--resources", nargs="*", choices=RECURSOS, default=None)
    args = p.parse_args(argv)
    settings = get_settings()
    run_id = nuevo_run_id()
    configurar_logging(settings, run_id)
    try:
        res = ejecutar_extraccion(settings, run_id, args.mode, args.resources)
    except (ExtractionError, requests.RequestException) as exc:
        LOG.error("Extracción fallida", extra={"error": str(exc)})
        return 1
    for r, m in res.items():
        if not r.startswith("_"):
            print(f"{r:<15} {m['filas_extraidas']:>7} filas  bronce={m['bronce']['accion']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())

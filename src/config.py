"""Configuración central, rutas del data lake y logging estructurado (JSON Lines).

Todas las credenciales se leen de variables de entorno (o de un archivo .env
local que NUNCA se versiona). Ningún secreto tiene valor por defecto en código.
"""
from __future__ import annotations

import json
import logging
import os
import sys
import uuid
from dataclasses import dataclass, field
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Optional

try:
    from dotenv import load_dotenv
except ImportError:  # python-dotenv es opcional en tiempo de ejecución
    load_dotenv = None

PROJECT_ROOT = Path(__file__).resolve().parents[1]

RECURSOS = ["programas", "periodos", "asignaturas", "docentes", "estudiantes", "matriculas", "calificaciones"]

CLAVES = {
    "programas": "id_programa",
    "periodos": "id_periodo",
    "asignaturas": "id_asignatura",
    "docentes": "id_docente",
    "estudiantes": "id_estudiante",
    "matriculas": "id_matricula",
    "calificaciones": "id_matricula",
}


class ConfigError(RuntimeError):
    """Configuración faltante o inválida."""


def _cargar_env() -> None:
    if load_dotenv is not None:
        load_dotenv(PROJECT_ROOT / ".env", override=False)


def _requerida(nombre: str) -> str:
    valor = os.environ.get(nombre, "").strip()
    if not valor:
        raise ConfigError(f"Falta la variable de entorno obligatoria {nombre}. "
                          f"Copia .env.example a .env y complétala.")
    return valor


@dataclass(frozen=True)
class Settings:
    api_base_url: str
    data_lake: Path
    log_dir: Path
    page_size: int = 500
    rate_limit_per_min: int = 55       # margen bajo el límite real de 60/min
    max_retries: int = 6
    backoff_base_s: float = 1.0
    backoff_max_s: float = 60.0
    request_timeout_s: float = 30.0
    token_margin_s: float = 30.0       # renovar el token 30 s antes de expirar
    fecha_referencia: date = field(default_factory=date.today)

    # Credenciales: se resuelven bajo demanda para no exigirlas en pasos que no las usan
    @property
    def client_id(self) -> str:
        return _requerida("CLIENT_ID")

    @property
    def client_secret(self) -> str:
        return _requerida("CLIENT_SECRET")

    @property
    def pii_salt(self) -> str:
        salt = _requerida("PII_SALT")
        if len(salt) < 16:
            raise ConfigError("PII_SALT debe tener al menos 16 caracteres.")
        return salt

    # Rutas del data lake
    @property
    def bronze_dir(self) -> Path:
        return self.data_lake / "bronze"

    @property
    def silver_dir(self) -> Path:
        return self.data_lake / "silver"

    @property
    def gold_dir(self) -> Path:
        return self.data_lake / "gold"

    @property
    def state_dir(self) -> Path:
        return self.data_lake / "state"


def get_settings() -> Settings:
    _cargar_env()
    ref = os.environ.get("FECHA_REFERENCIA", "").strip()
    return Settings(
        api_base_url=os.environ.get("API_BASE_URL", "http://localhost:8000").rstrip("/"),
        data_lake=Path(os.environ.get("DATA_LAKE_DIR", PROJECT_ROOT / "data_lake")),
        log_dir=Path(os.environ.get("LOG_DIR", PROJECT_ROOT / "logs")),
        page_size=int(os.environ.get("PAGE_SIZE", "500")),
        rate_limit_per_min=int(os.environ.get("CLIENT_RATE_LIMIT_PER_MIN", "55")),
        fecha_referencia=datetime.strptime(ref, "%Y-%m-%d").date() if ref else date.today(),
    )


def nuevo_run_id() -> str:
    return datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ") + "-" + uuid.uuid4().hex[:6]


def ahora_utc() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


# ---------------------------------------------------------------------------
# Logging estructurado
# ---------------------------------------------------------------------------
_RESERVADOS = set(vars(logging.LogRecord("", 0, "", 0, "", (), None)).keys()) | {"message", "asctime"}


class JsonFormatter(logging.Formatter):
    """Una línea JSON por evento: ts, nivel, logger, mensaje, run_id y campos extra."""

    def __init__(self, run_id: Optional[str] = None):
        super().__init__()
        self.run_id = run_id

    def format(self, record: logging.LogRecord) -> str:
        evento = {
            "ts": datetime.fromtimestamp(record.created, tz=timezone.utc).isoformat(timespec="milliseconds"),
            "level": record.levelname,
            "logger": record.name,
            "msg": record.getMessage(),
            "run_id": self.run_id,
        }
        for k, v in record.__dict__.items():
            if k not in _RESERVADOS and not k.startswith("_"):
                evento[k] = v
        if record.exc_info:
            evento["exc"] = self.formatException(record.exc_info)
        return json.dumps(evento, ensure_ascii=False, default=str)


class ConsolaFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        extras = {k: v for k, v in record.__dict__.items() if k not in _RESERVADOS and not k.startswith("_")}
        sufijo = (" | " + " ".join(f"{k}={v}" for k, v in extras.items())) if extras else ""
        return f"{datetime.now():%H:%M:%S} {record.levelname:<7} {record.name}: {record.getMessage()}{sufijo}"


def configurar_logging(settings: Settings, run_id: str, nivel: int = logging.INFO) -> None:
    settings.log_dir.mkdir(parents=True, exist_ok=True)
    raiz = logging.getLogger()
    raiz.setLevel(nivel)
    for h in list(raiz.handlers):
        raiz.removeHandler(h)
    archivo = logging.FileHandler(settings.log_dir / "pipeline.jsonl", encoding="utf-8")
    archivo.setFormatter(JsonFormatter(run_id))
    consola = logging.StreamHandler(sys.stdout)
    consola.setFormatter(ConsolaFormatter())
    raiz.addHandler(archivo)
    raiz.addHandler(consola)
    logging.getLogger("urllib3").setLevel(logging.WARNING)
    if hasattr(sys.stdout, "reconfigure"):
        try:
            sys.stdout.reconfigure(encoding="utf-8")
        except (ValueError, OSError):
            pass


def escribir_json_atomico(ruta: Path, contenido) -> None:
    """Escritura atómica (tmp + replace) para estados como los watermarks."""
    ruta.parent.mkdir(parents=True, exist_ok=True)
    tmp = ruta.with_suffix(ruta.suffix + ".tmp")
    tmp.write_text(json.dumps(contenido, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    os.replace(tmp, ruta)

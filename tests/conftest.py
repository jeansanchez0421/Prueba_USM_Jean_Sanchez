import sys
from pathlib import Path

import pandas as pd
import pytest

RAIZ = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(RAIZ))

from src.config import get_settings  # noqa: E402


@pytest.fixture(scope="session")
def settings():
    return get_settings()


def _cargar(carpeta: Path, nombre: str) -> pd.DataFrame:
    ruta = carpeta / f"{nombre}.parquet"
    if not ruta.exists():
        pytest.skip(f"No existe {ruta}. Ejecuta primero: python -m src.run_pipeline --mode full")
    return pd.read_parquet(ruta)


@pytest.fixture(scope="session")
def gold(settings):
    return lambda nombre: _cargar(settings.gold_dir, nombre)


@pytest.fixture(scope="session")
def silver(settings):
    return lambda nombre: _cargar(settings.silver_dir, nombre)

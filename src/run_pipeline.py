"""Orquestador maestro: extract -> bronze -> silver -> gold (+ pruebas de calidad).

Uso:
    python -m src.run_pipeline --mode full
    python -m src.run_pipeline --mode incremental
    python -m src.run_pipeline --skip-extract        # reconstruye Plata/Oro desde Bronce existente
Programación sugerida (cron, cada día 2:00 a. m.):
    0 2 * * * cd /ruta/proyecto && .venv/bin/python -m src.run_pipeline --mode incremental >> logs/cron.log 2>&1
"""
from __future__ import annotations

import argparse
import contextlib
import io
import logging
import re
import subprocess
import sys
import time
from pathlib import Path
from typing import Dict, List, Optional

import pandas as pd

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from src import alerta_temprana, bronze, gold, silver  # noqa: E402
from src.config import PROJECT_ROOT, ConfigError, configurar_logging, escribir_json_atomico, get_settings, nuevo_run_id  # noqa: E402
from src.extract import ExtractionError, ejecutar_extraccion  # noqa: E402

LOG = logging.getLogger("run_pipeline")


def correr_pytest() -> Dict[str, int]:
    cmd = [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", str(PROJECT_ROOT / "tests")]
    r = subprocess.run(cmd, cwd=PROJECT_ROOT, capture_output=True, text=True, encoding="utf-8", errors="replace")
    resultado = {"passed": 0, "failed": 0, "skipped": 0, "errors": 0, "exit_code": r.returncode}
    ultima = (r.stdout.strip().splitlines() or [""])[-1]
    for n, clave in re.findall(r"(\d+) (passed|failed|skipped|errors?)", ultima):
        resultado["errors" if clave.startswith("error") else clave] = int(n)
    if r.returncode != 0:
        LOG.error("Pytest reportó fallos", extra={"salida": r.stdout[-3000:]})
    return resultado


def imprimir_resumen(run_id: str, modo: str, ext: Optional[Dict], conteos_bronce: Dict, conteos_silver: Dict,
                     conteos_gold: Dict, pruebas: Optional[Dict], duraciones: Dict) -> None:
    lineas: List[str] = []
    a = lineas.append
    a("=" * 78)
    a(f" RESUMEN DEL PIPELINE  run_id={run_id}  modo={modo}")
    a("=" * 78)
    if ext:
        h = ext.get("_http", {})
        a(f" HTTP: {h.get('peticiones')} peticiones | 429 recibidos={h.get('respuestas_429')} | "
          f"reintentos 5xx/red={h.get('reintentos_5xx_red')} | tokens={h.get('renovaciones_token')}")
    a("")
    a(f" {'Recurso':<15}{'Extraídas':>10}{'Bronce(acum)':>14}{'Plata':>9}{'Cuarentena':>12}")
    a(" " + "-" * 59)
    for r, c in conteos_silver.items():
        extr = ext.get(r, {}).get("filas_extraidas", "-") if ext else "-"
        a(f" {r:<15}{extr!s:>10}{conteos_bronce.get(r, {}).get('filas_acumuladas', 0):>14}"
          f"{c['plata']:>9}{c['cuarentena']:>12}")
    tot_p = sum(c["plata"] for c in conteos_silver.values())
    tot_q = sum(c["cuarentena"] for c in conteos_silver.values())
    a(" " + "-" * 59)
    a(f" {'TOTAL':<15}{'':>10}{sum(v['filas_acumuladas'] for v in conteos_bronce.values()):>14}{tot_p:>9}{tot_q:>12}")
    a("")
    a(" Oro (modelo estrella):")
    for t, n in conteos_gold.items():
        a(f"   {t:<30}{n:>8}")
    a("")
    if pruebas:
        a(f" Pytest: {pruebas['passed']} pasaron, {pruebas['failed']} fallaron, {pruebas['skipped']} omitidas, "
          f"{pruebas['errors']} errores (exit={pruebas['exit_code']})")
    a(" Duración (s): " + ", ".join(f"{k}={v}" for k, v in duraciones.items()))
    a("")
    a(" Reproducir:")
    a("   python -m venv .venv && .venv\\Scripts\\activate   (Linux/Mac: source .venv/bin/activate)")
    a("   pip install -r requirements.txt")
    a("   copy .env.example .env                           (Linux/Mac: cp .env.example .env)")
    a("   python mock_api/server.py                        (en otra terminal)")
    a("   python -m src.run_pipeline --mode full")
    a("   python -m src.run_pipeline --mode incremental")
    a("   python -m pytest -q")
    a("=" * 78)
    print("\n".join(lineas))


def main(argv: Optional[List[str]] = None) -> int:
    p = argparse.ArgumentParser(description="Pipeline Bronce/Plata/Oro de la universidad (datos ficticios).")
    p.add_argument("--mode", choices=["full", "incremental"], default="full")
    p.add_argument("--skip-extract", action="store_true", help="No llamar a la API; usar Bronce existente.")
    p.add_argument("--skip-tests", action="store_true", help="No ejecutar pytest al final.")
    p.add_argument("--skip-alerta", action="store_true", help="No recalcular la alerta temprana.")
    args = p.parse_args(argv)

    settings = get_settings()
    run_id = nuevo_run_id()
    configurar_logging(settings, run_id)
    LOG.info("Inicio del pipeline", extra={"modo": args.mode, "fecha_referencia": str(settings.fecha_referencia)})
    duraciones: Dict[str, float] = {}
    ext = None
    try:
        if not args.skip_extract:
            t0 = time.monotonic()
            ext = ejecutar_extraccion(settings, run_id, args.mode)
            duraciones["extract+bronze"] = round(time.monotonic() - t0, 1)
        t0 = time.monotonic()
        conteos_silver = silver.construir_silver(settings)
        duraciones["silver"] = round(time.monotonic() - t0, 1)
        t0 = time.monotonic()
        conteos_gold = gold.construir_gold(settings)
        duraciones["gold"] = round(time.monotonic() - t0, 1)
        if not args.skip_alerta:
            t0 = time.monotonic()
            with contextlib.redirect_stdout(io.StringIO()):  # el reporte completo queda en docs/
                alerta_temprana.ejecutar(settings.gold_dir / "universidad.duckdb",
                                         settings.gold_dir / "alerta_temprana_estudiantes.csv",
                                         PROJECT_ROOT / "docs" / "resultados_alerta_temprana.md")
            conteos_gold["alerta_temprana_estudiantes"] = len(
                pd.read_csv(settings.gold_dir / "alerta_temprana_estudiantes.csv", usecols=["sk_estudiante"]))
            duraciones["alerta"] = round(time.monotonic() - t0, 1)
    except (ExtractionError, ConfigError, FileNotFoundError, AssertionError) as exc:
        LOG.error("Pipeline detenido", extra={"error": str(exc)})
        return 1

    pruebas = None
    if not args.skip_tests:
        t0 = time.monotonic()
        pruebas = correr_pytest()
        duraciones["pytest"] = round(time.monotonic() - t0, 1)

    conteos_bronce = bronze.contar_bronce(settings)
    escribir_json_atomico(settings.data_lake / "runs" / f"{run_id}.json", {
        "run_id": run_id, "modo": args.mode, "extraccion": ext, "bronce": conteos_bronce,
        "silver": conteos_silver, "gold": conteos_gold, "pytest": pruebas, "duraciones_s": duraciones})
    imprimir_resumen(run_id, args.mode, ext, conteos_bronce, conteos_silver, conteos_gold, pruebas, duraciones)
    LOG.info("Fin del pipeline", extra={"gold": conteos_gold, "pytest": pruebas})
    return 0 if (pruebas is None or pruebas["exit_code"] == 0) else 2


if __name__ == "__main__":
    sys.exit(main())

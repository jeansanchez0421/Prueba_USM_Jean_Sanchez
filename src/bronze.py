"""Capa Bronce: datos crudos, tal como los entrega la API, más metadatos de carga.

Diseño:
  - Un archivo por recurso y ejecución: data_lake/bronze/{recurso}/ingest_date=AAAA-MM-DD/{run_id}.jsonl.gz
    Se usa JSON Lines (no Parquet) para conservar el tipo original de cada valor
    (p. ej. nota_final llega a veces como número, a veces como texto "3,5" o null).
  - Cada registro lleva _ingested_at, _run_id, _source, _mode y _row (posición en la respuesta).
  - Manifest por recurso (_manifest.json) con hash SHA-256 del contenido, filas y modo.
  - Idempotencia: si el contenido extraído es idéntico al último snapshot del recurso, NO se escribe
    un archivo nuevo (se registra 'sin_cambios'). Ejecutar dos veces no duplica la capa bronce.
  - Bronce es append-only: nunca se modifican ni borran snapshots previos (trazabilidad / auditoría).
"""
from __future__ import annotations

import gzip
import hashlib
import json
import logging
from pathlib import Path
from typing import Dict, List, Optional

import pandas as pd

from src.config import Settings, ahora_utc, escribir_json_atomico

LOG = logging.getLogger("bronze")

COLUMNAS_META = ["_ingested_at", "_run_id", "_source", "_mode", "_row"]


def _hash_registros(registros: List[Dict]) -> str:
    h = hashlib.sha256()
    for r in registros:
        h.update(json.dumps(r, sort_keys=True, ensure_ascii=False).encode("utf-8"))
        h.update(b"\n")
    return h.hexdigest()


def _ruta_manifest(settings: Settings, recurso: str) -> Path:
    return settings.bronze_dir / recurso / "_manifest.json"


def leer_manifest(settings: Settings, recurso: str) -> List[Dict]:
    ruta = _ruta_manifest(settings, recurso)
    return json.loads(ruta.read_text(encoding="utf-8")) if ruta.exists() else []


def escribir_snapshot(settings: Settings, recurso: str, registros: List[Dict], run_id: str, modo: str,
                      meta: Optional[Dict] = None, fuente: str = "") -> Dict:
    manifest = leer_manifest(settings, recurso)
    contenido_hash = _hash_registros(registros)
    if not registros:
        LOG.info("Sin registros nuevos; no se escribe snapshot", extra={"recurso": recurso})
        return {"accion": "vacio", "filas": 0}
    if manifest and manifest[-1]["sha256"] == contenido_hash:
        LOG.info("Contenido idéntico al último snapshot; no se duplica", extra={"recurso": recurso,
                                                                                "sha256": contenido_hash[:12]})
        return {"accion": "sin_cambios", "filas": len(registros), "archivo": manifest[-1]["archivo"]}

    ingested_at = ahora_utc()
    destino = settings.bronze_dir / recurso / f"ingest_date={ingested_at[:10]}" / f"{run_id}.jsonl.gz"
    destino.parent.mkdir(parents=True, exist_ok=True)
    tmp = destino.with_suffix(".tmp")
    with gzip.open(tmp, "wt", encoding="utf-8") as fh:
        for i, r in enumerate(registros):
            fila = dict(r)
            fila.update({"_ingested_at": ingested_at, "_run_id": run_id, "_source": fuente, "_mode": modo, "_row": i})
            fh.write(json.dumps(fila, ensure_ascii=False) + "\n")
    tmp.replace(destino)

    manifest.append({"run_id": run_id, "ingested_at": ingested_at, "modo": modo, "filas": len(registros),
                     "sha256": contenido_hash, "archivo": str(destino.relative_to(settings.bronze_dir)),
                     **({"api": meta} if meta else {})})
    escribir_json_atomico(_ruta_manifest(settings, recurso), manifest)
    LOG.info("Snapshot bronce escrito", extra={"recurso": recurso, "filas": len(registros), "archivo": str(destino)})
    return {"accion": "escrito", "filas": len(registros), "archivo": str(destino.relative_to(settings.bronze_dir))}


def leer_bronce(settings: Settings, recurso: str) -> pd.DataFrame:
    """Lee todos los snapshots del recurso (en orden de ingesta) como texto/objeto, sin tipar."""
    manifest = leer_manifest(settings, recurso)
    if not manifest:
        raise FileNotFoundError(f"No hay datos en bronce para '{recurso}'. Ejecuta primero la extracción.")
    filas: List[Dict] = []
    for idx, entrada in enumerate(manifest):
        with gzip.open(settings.bronze_dir / entrada["archivo"], "rt", encoding="utf-8") as fh:
            for linea in fh:
                fila = json.loads(linea)
                fila["_snapshot"] = idx  # orden de ingesta: mayor = más reciente
                filas.append(fila)
    df = pd.DataFrame.from_records(filas)
    return df.astype(object).where(pd.notna(df), None)


def contar_bronce(settings: Settings) -> Dict[str, Dict[str, int]]:
    """Filas del último snapshot y filas acumuladas en bronce, por recurso."""
    out = {}
    for d in sorted(p for p in settings.bronze_dir.glob("*") if p.is_dir()):
        m = leer_manifest(settings, d.name)
        if m:
            out[d.name] = {"snapshots": len(m), "filas_ultimo_snapshot": m[-1]["filas"],
                           "filas_acumuladas": sum(x["filas"] for x in m)}
    return out

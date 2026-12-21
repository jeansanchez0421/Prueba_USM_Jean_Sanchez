"""Protección de datos personales (Ley 1581 de 2012 y Decreto 1377 de 2013).

Principios aplicados en la capa de análisis (Oro):
  - Seudonimización: identificadores directos se reemplazan por un hash SHA-256 con sal secreta
    (PII_SALT, desde .env). Sin la sal no es factible reidentificar por fuerza bruta sobre el espacio
    de cédulas; con la sal, el área autorizada puede reconciliar registros (seudonimización, no anonimización).
  - Enmascaramiento: correo, teléfono, nombres y apellidos se conservan solo en forma no identificable.
  - Minimización: fecha_nacimiento se convierte en año y rango de edad; el dato exacto no llega a Oro.

Campos PII según el diccionario: numero_documento, nombres, apellidos, correo, telefono, fecha_nacimiento.
"""
from __future__ import annotations

import hashlib
import hmac
from datetime import date
from typing import Optional

import pandas as pd

CAMPOS_PII = ["numero_documento", "nombres", "apellidos", "correo", "telefono", "fecha_nacimiento"]

RANGOS_EDAD = [(0, 17, "<18"), (18, 20, "18-20"), (21, 24, "21-24"), (25, 29, "25-29"), (30, 200, "30+")]


def hash_seudonimo(valor: Optional[str], salt: str, dominio: str) -> Optional[str]:
    """HMAC-SHA256(salt, dominio|valor). El dominio evita que el mismo valor en distintos campos
    produzca el mismo seudónimo (p. ej. documento vs. id_estudiante)."""
    if valor is None or (isinstance(valor, float) and pd.isna(valor)) or str(valor).strip() == "":
        return None
    mensaje = f"{dominio}|{str(valor).strip()}".encode("utf-8")
    return hmac.new(salt.encode("utf-8"), mensaje, hashlib.sha256).hexdigest()


def enmascarar_correo(correo: Optional[str]) -> Optional[str]:
    """est123@example.edu -> e*****@example.edu (se conserva el dominio para análisis)."""
    if not correo or "@" not in str(correo):
        return None
    usuario, dominio = str(correo).strip().split("@", 1)
    return f"{usuario[:1]}*****@{dominio}"


def enmascarar_telefono(telefono: Optional[str]) -> Optional[str]:
    """3001961529 -> ********29."""
    if telefono is None or str(telefono).strip() == "":
        return None
    t = "".join(ch for ch in str(telefono) if ch.isdigit())
    return "*" * max(len(t) - 2, 0) + t[-2:] if t else None


def enmascarar_nombre(texto: Optional[str]) -> Optional[str]:
    """'Fuentes Gómez' -> 'F*** G***' (solo iniciales)."""
    if texto is None or str(texto).strip() == "":
        return None
    return " ".join(f"{p[:1].upper()}***" for p in str(texto).split())


def rango_edad(fecha_nacimiento, referencia: date) -> str:
    if fecha_nacimiento is None or pd.isna(fecha_nacimiento):
        return "Desconocido"
    fn = pd.Timestamp(fecha_nacimiento).date()
    edad = referencia.year - fn.year - ((referencia.month, referencia.day) < (fn.month, fn.day))
    for minimo, maximo, etiqueta in RANGOS_EDAD:
        if minimo <= edad <= maximo:
            return etiqueta
    return "Desconocido"


def seudonimizar_estudiantes(df: pd.DataFrame, salt: str, referencia: date) -> pd.DataFrame:
    """Devuelve una copia SIN columnas PII en claro, con seudónimos y versiones enmascaradas."""
    out = df.copy()
    out["estudiante_key"] = out["id_estudiante"].map(lambda v: hash_seudonimo(v, salt, "id_estudiante"))
    out["documento_hash"] = [hash_seudonimo(f"{t}-{n}" if n else None, salt, "documento")
                             for t, n in zip(out["tipo_documento"], out["numero_documento"])]
    out["nombres_mask"] = out["nombres"].map(enmascarar_nombre)
    out["apellidos_mask"] = out["apellidos"].map(enmascarar_nombre)
    out["correo_mask"] = out["correo"].map(enmascarar_correo)
    out["telefono_mask"] = out["telefono"].map(enmascarar_telefono)
    fn = pd.to_datetime(out["fecha_nacimiento"], errors="coerce")
    out["anio_nacimiento"] = fn.dt.year.astype("Int64")
    out["rango_edad"] = fn.map(lambda v: rango_edad(v, referencia))
    return out.drop(columns=[c for c in CAMPOS_PII if c in out.columns])


def enmascarar_docentes(df: pd.DataFrame) -> pd.DataFrame:
    """Docentes también son titulares de datos: el correo no pasa a Oro y el nombre se enmascara."""
    out = df.copy()
    out["nombre_mask"] = out["nombre"].map(enmascarar_nombre)
    return out.drop(columns=[c for c in ("nombre", "correo") if c in out.columns])

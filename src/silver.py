"""Capa Plata: datos limpios, tipados, normalizados y deduplicados, con cuarentena explícita.

Reglas (todas quedan contadas en data_lake/silver/calidad_resumen.csv):
  ACCION = CUARENTENA  -> la fila sale de Plata y se guarda en cuarentena_{tabla}.parquet con su motivo.
  ACCION = NORMALIZADO -> el valor se corrigió de forma determinística (p. ej. '2026-I' -> '2026-1').
  ACCION = MARCADO     -> la fila se conserva, pero queda una marca en calidad_registros.parquet.
  ACCION = INFERIDO    -> se derivó un valor faltante desde otra tabla (con bandera en la fila).

Plata se recalcula completa desde Bronce en cada ejecución (volumen pequeño), lo que la hace
idempotente: misma Bronce => misma Plata. Entre snapshots, cada clave toma su versión más reciente.
"""
from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass, field
from datetime import date
from typing import Dict, List, Optional, Tuple

import pandas as pd

from src.bronze import leer_bronce
from src.config import CLAVES, RECURSOS, Settings, ahora_utc

LOG = logging.getLogger("silver")

NOTA_MIN, NOTA_MAX, NOTA_APROBATORIA = 0.0, 5.0, 3.0
ESTADOS_MATRICULA = {"Activa", "Retirada", "Cancelada"}
ESTADOS_ESTUDIANTE = {"Activo", "Inactivo", "Pérdida de calidad de estudiante"}
VINCULACIONES = {"Planta", "Cátedra", "Ocasional"}
EDAD_MIN = 14
RE_CORREO = re.compile(r"^[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}$")
RE_PERIODO = re.compile(r"^\s*(\d{4})\s*[-_/ ]?\s*(1|2|I|II)\s*$", re.IGNORECASE)
ROMANOS = {"1": "1", "2": "2", "I": "1", "II": "2"}
META_SALIDA = ["_run_id", "_ingested_at"]


# ---------------------------------------------------------------------------
# Utilidades de calidad
# ---------------------------------------------------------------------------
@dataclass
class Calidad:
    """Acumula cuarentena, marcas por registro y el resumen de reglas."""
    cuarentena: Dict[str, List[pd.DataFrame]] = field(default_factory=dict)
    marcas: List[pd.DataFrame] = field(default_factory=list)
    resumen: List[Dict] = field(default_factory=list)

    def regla(self, tabla: str, regla: str, accion: str, filas: int, entrada: int, descripcion: str) -> None:
        self.resumen.append({"capa": "silver", "tabla": tabla, "regla": regla, "accion": accion,
                             "filas_afectadas": int(filas), "filas_entrada": int(entrada),
                             "pct": round(100 * filas / entrada, 3) if entrada else 0.0,
                             "descripcion": descripcion})

    def a_cuarentena(self, tabla: str, df: pd.DataFrame, mascara: pd.Series, motivo: str,
                     descripcion: str, detalle: Optional[pd.Series] = None) -> pd.DataFrame:
        """Mueve las filas de la máscara a cuarentena y devuelve el resto."""
        mascara = mascara.fillna(False).astype(bool)
        entrada = len(df)
        sale = df[mascara]
        if len(sale):
            negocio = [c for c in sale.columns if not c.startswith("_")]
            q = pd.DataFrame({
                "tabla": tabla,
                "clave": sale[CLAVES[tabla]].astype(str).values,
                "motivo": motivo,
                "detalle": (detalle[mascara].astype(str).values if detalle is not None else descripcion),
                "registro_json": [json.dumps({k: _json_safe(v) for k, v in r.items()}, ensure_ascii=False)
                                  for r in sale[negocio].to_dict("records")],
                "_run_id": sale.get("_run_id", pd.Series(index=sale.index, dtype=object)).values,
                "_ingested_at": sale.get("_ingested_at", pd.Series(index=sale.index, dtype=object)).values,
                "cuarentena_en": ahora_utc(),
            })
            self.cuarentena.setdefault(tabla, []).append(q)
        self.regla(tabla, motivo, "CUARENTENA", len(sale), entrada, descripcion)
        return df[~mascara].copy()

    def marcar(self, tabla: str, df: pd.DataFrame, mascara: pd.Series, regla: str, accion: str,
               descripcion: str, detalle: Optional[pd.Series] = None) -> None:
        mascara = mascara.fillna(False).astype(bool)
        if mascara.any():
            self.marcas.append(pd.DataFrame({
                "tabla": tabla, "clave": df.loc[mascara, CLAVES[tabla]].astype(str).values, "regla": regla,
                "accion": accion,
                "detalle": detalle[mascara].astype(str).values if detalle is not None else descripcion,
            }))
        self.regla(tabla, regla, accion, int(mascara.sum()), len(df), descripcion)


def _json_safe(v):
    if v is None or (isinstance(v, float) and pd.isna(v)):
        return None
    if isinstance(v, (pd.Timestamp, date)):
        return v.isoformat()
    if hasattr(v, "item"):
        return v.item()
    return v


def normalizar_periodo(valor) -> Optional[str]:
    """'2026 1', '2026-I', '2026_II', '2025-2' -> 'AAAA-S'. Devuelve None si no es reconocible."""
    if valor is None or (isinstance(valor, float) and pd.isna(valor)):
        return None
    m = RE_PERIODO.match(str(valor))
    if not m:
        return None
    return f"{m.group(1)}-{ROMANOS[m.group(2).upper()]}"


def a_float_nota(valor) -> Tuple[Optional[float], bool, bool]:
    """Convierte una nota a float. Devuelve (valor, tenia_coma_decimal, no_numerico)."""
    if valor is None or (isinstance(valor, float) and pd.isna(valor)) or str(valor).strip() == "":
        return None, False, False
    if isinstance(valor, (int, float)) and not isinstance(valor, bool):
        return float(valor), False, False
    texto = str(valor).strip()
    coma = bool(re.fullmatch(r"-?\d+,\d+", texto))
    try:
        return float(texto.replace(",", ".")), coma, False
    except ValueError:
        return None, False, True


def vacio(s: pd.Series) -> pd.Series:
    return s.isna() | (s.astype(str).str.strip() == "")


def recortar_textos(tabla: str, df: pd.DataFrame, cal: Calidad) -> pd.DataFrame:
    cambios = pd.Series(False, index=df.index)
    for c in [c for c in df.columns if not c.startswith("_")]:
        es_txt = df[c].map(lambda v: isinstance(v, str))
        if es_txt.any():
            nuevo = df[c].where(~es_txt, df[c].astype(str).str.strip().str.replace(r"\s{2,}", " ", regex=True))
            cambios |= es_txt & (nuevo != df[c])
            df[c] = nuevo
            df.loc[es_txt & (df[c] == ""), c] = None   # cadena vacía => nulo explícito
    cal.regla(tabla, "ESPACIOS_RECORTADOS", "NORMALIZADO", int(cambios.sum()), len(df),
              "Espacios al inicio/fin o repetidos eliminados; cadenas vacías convertidas a nulo.")
    return df


def ultima_version(tabla: str, df: pd.DataFrame, cal: Calidad) -> pd.DataFrame:
    """Entre snapshots de bronce, cada clave conserva solo las filas del snapshot más reciente que la trae.
    Esto evita duplicar por re-ejecuciones o cargas incrementales, sin ocultar duplicados de la fuente."""
    clave = CLAVES[tabla]
    maximo = df.groupby(clave, dropna=False)["_snapshot"].transform("max")
    entrada = len(df)
    out = df[df["_snapshot"] == maximo].copy()
    cal.regla(tabla, "VERSION_ANTERIOR_DESCARTADA", "DEDUP_INGESTA", entrada - len(out), entrada,
              "Filas de snapshots anteriores reemplazadas por una versión más reciente de la misma clave "
              "(efecto de re-ejecuciones/incrementales; no es un problema de la fuente).")
    return out


def cuarentena_duplicados_exactos(tabla: str, df: pd.DataFrame, cal: Calidad, motivo: str = "DUPLICADO_EXACTO",
                                  descripcion: str = "Fila idéntica a otra en todas las columnas de negocio; "
                                                     "se conserva la primera aparición.") -> pd.DataFrame:
    negocio = [c for c in df.columns if not c.startswith("_")]
    firma = df[negocio].astype(str)
    dup = firma.duplicated(keep="first")
    return cal.a_cuarentena(tabla, df, dup, motivo, descripcion)


def resolver_conflictos_clave(tabla: str, df: pd.DataFrame, cal: Calidad, orden: List[str],
                              ascendente: List[bool]) -> pd.DataFrame:
    """Misma clave con valores distintos: gana la primera según 'orden'; el resto va a cuarentena."""
    clave = CLAVES[tabla]
    df = df.sort_values([clave] + orden + ["_row"], ascending=[True] + ascendente + [True], kind="mergesort")
    perdedor = df.duplicated(subset=[clave], keep="first")
    df = cal.a_cuarentena(tabla, df, perdedor, "DUPLICADO_CLAVE_CONFLICTO",
                          f"Misma {clave} con valores distintos; se conserva la versión con mayor "
                          f"fecha_modificacion y datos válidos.")
    return df.sort_values("_row", kind="mergesort")


def _fecha(s: pd.Series) -> pd.Series:
    return pd.to_datetime(s, errors="coerce")


def _salida(df: pd.DataFrame, columnas: List[str]) -> pd.DataFrame:
    return df[columnas + [c for c in META_SALIDA if c in df.columns]].reset_index(drop=True)


# ---------------------------------------------------------------------------
# Tablas maestras
# ---------------------------------------------------------------------------
def silver_programas(raw: pd.DataFrame, cal: Calidad) -> pd.DataFrame:
    t = "programas"
    df = recortar_textos(t, ultima_version(t, raw, cal), cal)
    df = cuarentena_duplicados_exactos(t, df, cal)
    df = cal.a_cuarentena(t, df, vacio(df["id_programa"]), "CLAVE_NULA", "id_programa vacío.")
    df["fecha_modificacion"] = _fecha(df["fecha_modificacion"])
    return _salida(df, ["id_programa", "nombre", "nivel", "modalidad", "fecha_modificacion"])


def silver_periodos(raw: pd.DataFrame, cal: Calidad, ref: date) -> pd.DataFrame:
    t = "periodos"
    df = recortar_textos(t, ultima_version(t, raw, cal), cal)
    df = cuarentena_duplicados_exactos(t, df, cal)
    norm = df["id_periodo"].map(normalizar_periodo)
    cal.marcar(t, df, norm.notna() & (norm != df["id_periodo"]), "PERIODO_NORMALIZADO", "NORMALIZADO",
               "Formato de periodo llevado a AAAA-S.", df["id_periodo"])
    df = cal.a_cuarentena(t, df, norm.isna(), "PERIODO_FORMATO_INVALIDO", "id_periodo no reconocible.")
    df["id_periodo"] = df["id_periodo"].map(normalizar_periodo)
    for c in ("fecha_inicio", "fecha_fin", "fecha_modificacion"):
        df[c] = _fecha(df[c])
    df = cal.a_cuarentena(t, df, df["fecha_inicio"] > df["fecha_fin"], "FECHA_INICIO_MAYOR_A_FIN",
                          "fecha_inicio posterior a fecha_fin.")
    df["fecha_inicio"], df["fecha_fin"] = df["fecha_inicio"].dt.date, df["fecha_fin"].dt.date
    df["esta_cerrado"] = df["fecha_fin"].map(lambda f: f is not None and not pd.isna(f) and f < ref)
    return _salida(df, ["id_periodo", "fecha_inicio", "fecha_fin", "esta_cerrado", "fecha_modificacion"])


def silver_docentes(raw: pd.DataFrame, cal: Calidad) -> pd.DataFrame:
    t = "docentes"
    df = recortar_textos(t, ultima_version(t, raw, cal), cal)
    df = cuarentena_duplicados_exactos(t, df, cal)
    df = resolver_conflictos_clave(t, df, cal, ["fecha_modificacion"], [False])
    df = cal.a_cuarentena(t, df, ~df["vinculacion"].isin(VINCULACIONES), "VINCULACION_INVALIDA",
                          f"vinculacion fuera de {sorted(VINCULACIONES)}.", df["vinculacion"])
    correo_mal = ~vacio(df["correo"]) & ~df["correo"].astype(str).str.fullmatch(RE_CORREO.pattern)
    cal.marcar(t, df, correo_mal, "CORREO_FORMATO_INVALIDO", "MARCADO", "Correo con formato inválido.")
    df["fecha_modificacion"] = _fecha(df["fecha_modificacion"])
    return _salida(df, ["id_docente", "nombre", "correo", "vinculacion", "fecha_modificacion"])


def silver_asignaturas(raw: pd.DataFrame, programas: pd.DataFrame, cal: Calidad) -> pd.DataFrame:
    t = "asignaturas"
    df = recortar_textos(t, ultima_version(t, raw, cal), cal)
    df = cuarentena_duplicados_exactos(t, df, cal)
    df = resolver_conflictos_clave(t, df, cal, ["fecha_modificacion"], [False])
    df = cal.a_cuarentena(t, df, ~df["id_programa"].isin(set(programas["id_programa"])), "PROGRAMA_HUERFANO",
                          "id_programa inexistente en programas.", df["id_programa"])
    df["creditos"] = pd.to_numeric(df["creditos"], errors="coerce").astype("Int64")
    df["semestre"] = pd.to_numeric(df["semestre"], errors="coerce").astype("Int64")
    df = cal.a_cuarentena(t, df, df["creditos"].isna() | (df["creditos"] < 1), "CREDITOS_INVALIDOS",
                          "creditos no numérico o < 1.")
    df["fecha_modificacion"] = _fecha(df["fecha_modificacion"])
    return _salida(df, ["id_asignatura", "id_programa", "nombre", "creditos", "semestre", "fecha_modificacion"])


# ---------------------------------------------------------------------------
# Estudiantes
# ---------------------------------------------------------------------------
def silver_estudiantes(raw: pd.DataFrame, programas: pd.DataFrame, periodos: pd.DataFrame,
                       asignaturas: pd.DataFrame, matriculas_raw: pd.DataFrame, cal: Calidad,
                       ref: date) -> pd.DataFrame:
    t = "estudiantes"
    df = recortar_textos(t, ultima_version(t, raw, cal), cal)
    df = cuarentena_duplicados_exactos(t, df, cal)
    df = resolver_conflictos_clave(t, df, cal, ["fecha_modificacion"], [False])

    # Persona duplicada: mismo tipo+número de documento en varios id_estudiante.
    con_matriculas = set(matriculas_raw["id_estudiante"].dropna())
    df["_tiene_mat"] = df["id_estudiante"].isin(con_matriculas)
    df = df.sort_values(["tipo_documento", "numero_documento", "_tiene_mat", "id_estudiante"],
                        ascending=[True, True, False, True], kind="mergesort")
    dup_persona = ~vacio(df["numero_documento"]) & df.duplicated(subset=["tipo_documento", "numero_documento"],
                                                                 keep="first")
    sobrevive = df.drop_duplicates(subset=["tipo_documento", "numero_documento"], keep="first") \
        .set_index(["tipo_documento", "numero_documento"])["id_estudiante"]
    detalle = pd.Series([f"duplica a {sobrevive.get((a, b), '?')}" for a, b in
                         zip(df["tipo_documento"], df["numero_documento"])], index=df.index)
    df = cal.a_cuarentena(t, df, dup_persona, "DUPLICADO_PERSONA",
                          "Mismo tipo+número de documento que otro id_estudiante; se conserva el id que tiene "
                          "matrículas (o el menor).", detalle)
    df = df.sort_values("_row", kind="mergesort").drop(columns="_tiene_mat")

    # Formato de nombres: MAYÚSCULAS -> Título (normalización cosmética, la PII se enmascara en Oro)
    for c in ("nombres", "apellidos"):
        mayus = df[c].notna() & (df[c] == df[c].str.upper()) & (df[c].str.len() > 1)
        cal.marcar(t, df, mayus, f"{c.upper()}_MAYUSCULAS", "NORMALIZADO", f"{c} en MAYÚSCULAS llevado a Título.")
        df.loc[mayus, c] = df.loc[mayus, c].str.title()

    # Dominios
    df["tipo_documento"] = df["tipo_documento"].str.upper()
    df["estrato"] = pd.to_numeric(df["estrato"], errors="coerce").astype("Int64")
    cal.marcar(t, df, df["estrato"].isna() | ~df["estrato"].between(1, 6), "ESTRATO_INVALIDO", "MARCADO",
               "estrato fuera de 1..6 o vacío.")
    df = cal.a_cuarentena(t, df, ~df["estado"].isin(ESTADOS_ESTUDIANTE), "ESTADO_INVALIDO",
                          f"estado fuera de {sorted(ESTADOS_ESTUDIANTE)}.", df["estado"])

    # Programa: vacío -> se infiere de sus matrículas si todas pertenecen a un único programa
    df["programa_inferido"] = False
    sin_prog = vacio(df["id_programa"])
    cal.regla(t, "PROGRAMA_FALTANTE", "MARCADO", int(sin_prog.sum()), len(df), "id_programa vacío en la fuente.")
    m = matriculas_raw[["id_estudiante", "id_asignatura"]].merge(asignaturas[["id_asignatura", "id_programa"]],
                                                               on="id_asignatura", how="inner")
    unico = m.groupby("id_estudiante")["id_programa"].agg(lambda s: s.iloc[0] if s.nunique() == 1 else None)
    inferible = sin_prog & df["id_estudiante"].map(unico).notna()
    df.loc[inferible, "id_programa"] = df.loc[inferible, "id_estudiante"].map(unico)
    df.loc[inferible, "programa_inferido"] = True
    cal.marcar(t, df, inferible, "PROGRAMA_INFERIDO_DE_MATRICULAS", "INFERIDO",
               "id_programa vacío inferido porque todas sus matrículas son de un único programa.",
               df["id_programa"])
    cal.marcar(t, df, vacio(df["id_programa"]), "PROGRAMA_NO_INFERIBLE", "MARCADO",
               "Sin id_programa y sin matrículas para inferirlo; se asigna al miembro desconocido en Oro.")
    df = cal.a_cuarentena(t, df, ~vacio(df["id_programa"]) & ~df["id_programa"].isin(set(programas["id_programa"])),
                          "PROGRAMA_HUERFANO", "id_programa inexistente en programas.", df["id_programa"])

    # Periodo de ingreso: normalizar y CONSERVAR aunque no exista en el catálogo (miembro inferido en Oro)
    norm = df["periodo_ingreso"].map(normalizar_periodo)
    cal.marcar(t, df, norm.notna() & (norm != df["periodo_ingreso"]), "PERIODO_INGRESO_NORMALIZADO",
               "NORMALIZADO", "Formato llevado a AAAA-S.", df["periodo_ingreso"])
    cal.marcar(t, df, norm.isna() & ~vacio(df["periodo_ingreso"]), "PERIODO_INGRESO_FORMATO_INVALIDO", "MARCADO",
               "periodo_ingreso no reconocible; se deja nulo.", df["periodo_ingreso"])
    df["periodo_ingreso"] = norm
    df["periodo_ingreso_en_catalogo"] = df["periodo_ingreso"].isin(set(periodos["id_periodo"]))
    cal.marcar(t, df, df["periodo_ingreso"].notna() & ~df["periodo_ingreso_en_catalogo"],
               "PERIODO_INGRESO_FUERA_DE_CATALOGO", "INFERIDO",
               "Cohorte anterior al catálogo de periodos: se conserva y genera un miembro inferido en dim_periodo.",
               df["periodo_ingreso"])

    # Correo / teléfono
    cal.marcar(t, df, vacio(df["correo"]), "CORREO_FALTANTE", "MARCADO", "correo vacío.")
    correo_mal = ~vacio(df["correo"]) & ~df["correo"].astype(str).str.fullmatch(RE_CORREO.pattern)
    cal.marcar(t, df, correo_mal, "CORREO_FORMATO_INVALIDO", "MARCADO", "Correo con formato inválido.")
    tel = df["telefono"].astype(str)
    cal.marcar(t, df, ~vacio(df["telefono"]) & ~tel.str.fullmatch(r"3\d{9}"), "TELEFONO_FORMATO_INVALIDO",
               "MARCADO", "Teléfono distinto a celular colombiano de 10 dígitos.")

    # Fecha de nacimiento futura o implausible -> nulo (se conserva el valor original en la marca)
    fn = _fecha(df["fecha_nacimiento"])
    edad = (pd.Timestamp(ref) - fn).dt.days / 365.25
    invalida = (~vacio(df["fecha_nacimiento"]) & fn.isna()) | (fn > pd.Timestamp(ref)) | (edad < EDAD_MIN)
    cal.marcar(t, df, invalida, "FECHA_NACIMIENTO_INVALIDA", "MARCADO",
               f"Fecha de nacimiento futura, no parseable o edad < {EDAD_MIN}; se deja nula.", df["fecha_nacimiento"])
    df["fecha_nacimiento"] = fn.where(~invalida).dt.date
    df["fecha_modificacion"] = _fecha(df["fecha_modificacion"])
    return _salida(df, ["id_estudiante", "tipo_documento", "numero_documento", "nombres", "apellidos", "correo",
                        "telefono", "fecha_nacimiento", "estrato", "id_programa", "programa_inferido",
                        "periodo_ingreso", "periodo_ingreso_en_catalogo", "estado", "fecha_modificacion"])


# ---------------------------------------------------------------------------
# Matrículas
# ---------------------------------------------------------------------------
def silver_matriculas(raw: pd.DataFrame, estudiantes: pd.DataFrame, asignaturas: pd.DataFrame,
                      docentes: pd.DataFrame, periodos: pd.DataFrame, cal: Calidad) -> pd.DataFrame:
    t = "matriculas"
    df = recortar_textos(t, ultima_version(t, raw, cal), cal)
    # 1) Duplicados exactos tal como vienen de la fuente
    df = cuarentena_duplicados_exactos(t, df, cal)
    # 2) Integridad referencial de asignatura (antes de resolver conflictos: la versión huérfana es la inválida)
    df = cal.a_cuarentena(t, df, ~df["id_asignatura"].isin(set(asignaturas["id_asignatura"])), "ASIGNATURA_HUERFANA",
                          "id_asignatura inexistente en asignaturas.", df["id_asignatura"])
    # 3) Periodo: normalizar formato
    norm = df["periodo"].map(normalizar_periodo)
    cal.marcar(t, df, norm.notna() & (norm != df["periodo"]), "PERIODO_NORMALIZADO", "NORMALIZADO",
               "Formatos '2026 1', '2025-II', '2026-I' llevados a AAAA-S.", df["periodo"])
    df["periodo"] = norm
    df = cal.a_cuarentena(t, df, df["periodo"].isna() | ~df["periodo"].isin(set(periodos["id_periodo"])),
                          "PERIODO_HUERFANO", "Periodo no reconocible o inexistente en periodos.")
    # 4) Duplicados que solo diferían por el formato del periodo
    df = cuarentena_duplicados_exactos(t, df, cal, "DUPLICADO_TRAS_NORMALIZACION",
                                       "Fila idéntica a otra una vez normalizado el periodo.")
    # 5) Otras FK
    df = cal.a_cuarentena(t, df, ~df["id_estudiante"].isin(set(estudiantes["id_estudiante"])), "ESTUDIANTE_HUERFANO",
                          "id_estudiante inexistente (o en cuarentena) en estudiantes.", df["id_estudiante"])
    df = cal.a_cuarentena(t, df, ~df["id_docente"].isin(set(docentes["id_docente"])), "DOCENTE_HUERFANO",
                          "id_docente inexistente en docentes.", df["id_docente"])
    df = cal.a_cuarentena(t, df, ~df["estado"].isin(ESTADOS_MATRICULA), "ESTADO_INVALIDO",
                          f"estado fuera de {sorted(ESTADOS_MATRICULA)}.", df["estado"])
    # 6) Fechas: fecha_matricula futura o posterior al fin del periodo -> se anula y se marca
    df["fecha_matricula_fuente"] = df["fecha_matricula"]
    fm = _fecha(df["fecha_matricula"])
    fin = df["periodo"].map(periodos.set_index("id_periodo")["fecha_fin"]).map(
        lambda d: pd.Timestamp(d) if d is not None and not pd.isna(d) else pd.NaT)
    fecha_mod = _fecha(df["fecha_modificacion"])
    invalida = (~vacio(df["fecha_matricula"]) & fm.isna()) | (fm > fin) | (fm > fecha_mod)
    df["fecha_matricula_valida"] = ~invalida & fm.notna()
    # 7) Conflictos de clave restantes: gana la de mayor fecha_modificacion y fecha válida
    df["_fm_valida"] = df["fecha_matricula_valida"]
    df = resolver_conflictos_clave(t, df, cal, ["fecha_modificacion", "_fm_valida"], [False, False])
    fm = _fecha(df["fecha_matricula"])
    cal.marcar(t, df, ~df["fecha_matricula_valida"], "FECHA_MATRICULA_INVALIDA", "MARCADO",
               "fecha_matricula futura o posterior al fin del periodo / a fecha_modificacion; se deja nula.",
               df["fecha_matricula_fuente"])
    df["fecha_matricula"] = fm.where(df["fecha_matricula_valida"]).dt.date
    df["fecha_modificacion"] = _fecha(df["fecha_modificacion"])
    return _salida(df, ["id_matricula", "id_estudiante", "id_asignatura", "id_docente", "periodo", "estado",
                        "fecha_matricula", "fecha_matricula_fuente", "fecha_matricula_valida", "fecha_modificacion"])


# ---------------------------------------------------------------------------
# Calificaciones
# ---------------------------------------------------------------------------
def silver_calificaciones(raw: pd.DataFrame, matriculas: pd.DataFrame, ids_matricula_cuarentena: set,
                          periodos: pd.DataFrame, cal: Calidad) -> pd.DataFrame:
    t = "calificaciones"
    df = recortar_textos(t, ultima_version(t, raw, cal), cal)
    df = cuarentena_duplicados_exactos(t, df, cal)
    df = resolver_conflictos_clave(t, df, cal, ["fecha_modificacion"], [False])

    # Notas: coma decimal -> punto; no numéricas -> cuarentena
    coma_total = pd.Series(False, index=df.index)
    no_num_total = pd.Series(False, index=df.index)
    for c in ("corte1", "corte2", "corte3", "nota_final"):
        conv = df[c].map(a_float_nota)
        df[c] = conv.map(lambda x: x[0]).astype("Float64")
        coma_total |= conv.map(lambda x: x[1])
        no_num_total |= conv.map(lambda x: x[2])
    cal.marcar(t, df, coma_total, "NOTA_COMA_DECIMAL", "NORMALIZADO", "Nota con coma decimal ('3,5') convertida a 3.5.")
    df = cal.a_cuarentena(t, df, no_num_total, "NOTA_NO_NUMERICA", "Alguna nota no es numérica.")

    fuera = pd.Series(False, index=df.index)
    for c in ("corte1", "corte2", "corte3", "nota_final"):
        fuera |= df[c].notna() & ((df[c] < NOTA_MIN) | (df[c] > NOTA_MAX))
    detalle = df["nota_final"].astype(str).radd("nota_final=")
    df = cal.a_cuarentena(t, df, fuera, "NOTA_FUERA_DE_RANGO",
                          "Alguna nota fuera de [0.0, 5.0] (p. ej. -1.0, 5.7, 6.0, 50.0).", detalle)

    df["inasistencias"] = pd.to_numeric(df["inasistencias"], errors="coerce").astype("Int64")
    df = cal.a_cuarentena(t, df, df["inasistencias"].isna() | (df["inasistencias"] < 0), "INASISTENCIAS_INVALIDAS",
                          "inasistencias vacías o negativas.")

    # Integridad con matrículas de Plata
    en_q = df["id_matricula"].isin(ids_matricula_cuarentena) & ~df["id_matricula"].isin(set(matriculas["id_matricula"]))
    df = cal.a_cuarentena(t, df, en_q, "MATRICULA_EN_CUARENTENA",
                          "La matrícula asociada fue enviada a cuarentena (p. ej. asignatura huérfana).")
    df = cal.a_cuarentena(t, df, ~df["id_matricula"].isin(set(matriculas["id_matricula"])), "MATRICULA_HUERFANA",
                          "id_matricula inexistente en matrículas.")

    # Nota final vacía: se decide según estado de la matrícula y si el periodo ya cerró
    ctx = df[["id_matricula"]].merge(matriculas[["id_matricula", "estado", "periodo"]], on="id_matricula", how="left")
    ctx["cerrado"] = ctx["periodo"].map(periodos.set_index("id_periodo")["esta_cerrado"]).fillna(False)
    ctx.index = df.index
    sin_nota = df["nota_final"].isna()
    activa_cerrada = sin_nota & (ctx["estado"] == "Activa") & ctx["cerrado"].astype(bool)
    activa_abierta = sin_nota & (ctx["estado"] == "Activa") & ~ctx["cerrado"].astype(bool)
    no_aplica = sin_nota & ctx["estado"].isin(["Retirada", "Cancelada"])
    df["estado_nota"] = "CALIFICADA"
    df.loc[activa_cerrada, "estado_nota"] = "NOTA_FALTANTE_REVISAR"
    df.loc[activa_abierta, "estado_nota"] = "NOTA_PENDIENTE"
    df.loc[no_aplica, "estado_nota"] = "SIN_NOTA_RETIRO_CANCELACION"
    cal.marcar(t, df, activa_cerrada, "NOTA_FALTANTE_REVISAR", "MARCADO",
               "nota_final vacía en matrícula Activa de un periodo cerrado: requiere revisión con Registro.")
    cal.marcar(t, df, activa_abierta, "NOTA_PENDIENTE", "MARCADO",
               "nota_final vacía en matrícula Activa de un periodo aún abierto.")
    cal.marcar(t, df, no_aplica, "SIN_NOTA_RETIRO_CANCELACION", "MARCADO",
               "nota_final vacía en matrícula Retirada/Cancelada: válida sin nota.")

    # Aprobación: se recalcula desde la nota y se compara con la fuente
    df["aprobada_fuente"] = df["aprobada"].map(lambda v: None if v is None else str(v).strip().lower() == "true")
    df["aprobada"] = df["nota_final"].map(lambda n: None if pd.isna(n) else bool(n >= NOTA_APROBATORIA)).astype("boolean")
    incons = df["aprobada"].notna() & df["aprobada_fuente"].notna() & \
        (df["aprobada"].astype(object) != df["aprobada_fuente"])
    cal.marcar(t, df, incons, "APROBADA_INCONSISTENTE", "MARCADO",
               "aprobada de la fuente no coincide con nota_final >= 3.0; se usa el valor recalculado.")
    cal.marcar(t, df, df["aprobada"].isna() & df["aprobada_fuente"].notna(), "APROBADA_SIN_NOTA", "MARCADO",
               "La fuente trae aprobada pero nota_final está vacía; no se puede verificar (aprobada=nulo).")
    df["aprobada_fuente"] = df["aprobada_fuente"].astype("boolean")
    df["fecha_modificacion"] = _fecha(df["fecha_modificacion"])
    return _salida(df, ["id_matricula", "corte1", "corte2", "corte3", "nota_final", "inasistencias", "aprobada",
                        "aprobada_fuente", "estado_nota", "fecha_modificacion"])


# ---------------------------------------------------------------------------
# Orquestación de Plata
# ---------------------------------------------------------------------------
def construir_silver(settings: Settings) -> Dict[str, Dict[str, int]]:
    ref = settings.fecha_referencia
    cal = Calidad()
    raw = {r: leer_bronce(settings, r) for r in RECURSOS}
    entrada = {r: len(df) for r, df in raw.items()}

    programas = silver_programas(raw["programas"], cal)
    periodos = silver_periodos(raw["periodos"], cal, ref)
    docentes = silver_docentes(raw["docentes"], cal)
    asignaturas = silver_asignaturas(raw["asignaturas"], programas, cal)
    mat_vigentes = raw["matriculas"][raw["matriculas"]["_snapshot"] ==
                                     raw["matriculas"].groupby("id_matricula")["_snapshot"].transform("max")]
    estudiantes = silver_estudiantes(raw["estudiantes"], programas, periodos, asignaturas, mat_vigentes, cal, ref)
    matriculas = silver_matriculas(raw["matriculas"], estudiantes, asignaturas, docentes, periodos, cal)
    ids_q = set(pd.concat(cal.cuarentena.get("matriculas", [pd.DataFrame(columns=["clave"])]))["clave"])
    calificaciones = silver_calificaciones(raw["calificaciones"], matriculas, ids_q, periodos, cal)

    limpias = {"programas": programas, "periodos": periodos, "docentes": docentes, "asignaturas": asignaturas,
               "estudiantes": estudiantes, "matriculas": matriculas, "calificaciones": calificaciones}

    out = settings.silver_dir
    out.mkdir(parents=True, exist_ok=True)
    conteos: Dict[str, Dict[str, int]] = {}
    for nombre, df in limpias.items():
        df.to_parquet(out / f"{nombre}.parquet", index=False)
        q = pd.concat(cal.cuarentena[nombre], ignore_index=True) if nombre in cal.cuarentena else \
            pd.DataFrame({c: pd.Series(dtype="string") for c in
                          ["tabla", "clave", "motivo", "detalle", "registro_json", "_run_id",
                           "_ingested_at", "cuarentena_en"]})
        q.to_parquet(out / f"cuarentena_{nombre}.parquet", index=False)
        conteos[nombre] = {"bronce_leidas": entrada[nombre], "plata": len(df), "cuarentena": len(q)}
        cal.regla(nombre, "FILAS_PLATA", "CONTEO", len(df), entrada[nombre], "Filas limpias en Plata.")
        cal.regla(nombre, "FILAS_CUARENTENA", "CONTEO", len(q), entrada[nombre], "Filas en cuarentena.")
        LOG.info("Tabla plata escrita", extra={"tabla": nombre, **conteos[nombre]})

    marcas = pd.concat(cal.marcas, ignore_index=True) if cal.marcas else \
        pd.DataFrame(columns=["tabla", "clave", "regla", "accion", "detalle"])
    marcas.to_parquet(out / "calidad_registros.parquet", index=False)
    resumen = pd.DataFrame(cal.resumen)
    resumen = resumen[(resumen["filas_afectadas"] > 0) | resumen["accion"].isin(["CUARENTENA", "CONTEO"])]
    resumen.to_csv(out / "calidad_resumen.csv", index=False, encoding="utf-8-sig")
    # Validación de cierre: entrada = plata + cuarentena + versiones anteriores descartadas
    for nombre, c in conteos.items():
        descartadas = int(resumen[(resumen.tabla == nombre) & (resumen.regla == "VERSION_ANTERIOR_DESCARTADA")]
                          ["filas_afectadas"].sum())
        if c["bronce_leidas"] != c["plata"] + c["cuarentena"] + descartadas:
            raise AssertionError(f"Conciliación fallida en {nombre}: {c} descartadas={descartadas}")
    return conteos

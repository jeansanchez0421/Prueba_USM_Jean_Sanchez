#!/usr/bin/env python3
"""
eda_calidad.py - Auditoría exploratoria de calidad de datos (solo lectura).

Audita todos los archivos data/*.csv de la prueba técnica y genera un reporte
en consola y en Markdown con:
  1. Perfilado: filas, columnas y tipos de datos (pandas + tipo semántico).
  2. Valores nulos / vacíos por columna.
  3. Duplicados exactos y duplicados por clave primaria.
  4. Integridad referencial (IDs huérfanos entre tablas).
  5. Inconsistencias de dominio (notas, aprobación, fechas, catálogos,
     espacios en blanco, formatos de correo/teléfono/documento/periodo).

NO modifica los datos: lee todo como texto (dtype=str) para ver los valores
exactamente como vienen en el archivo, sin conversiones silenciosas.

Uso:
    python eda_calidad.py --data-dir data --output reporte_calidad.md
    python eda_calidad.py --data-dir data --fecha-referencia 2026-12-15 --max-ejemplos 5

Requisitos: Python 3.9+, pandas >= 1.3
"""
from __future__ import annotations

import argparse
import logging
import re
import sys
from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import Path
from typing import Dict, List, Optional

import pandas as pd

# ---------------------------------------------------------------------------
# Configuración: reglas tomadas del README y docs/diccionario_de_datos.md
# ---------------------------------------------------------------------------
LOG = logging.getLogger("eda_calidad")

CLAVES_PRIMARIAS: Dict[str, List[str]] = {
    "programas": ["id_programa"],
    "periodos": ["id_periodo"],
    "asignaturas": ["id_asignatura"],
    "docentes": ["id_docente"],
    "estudiantes": ["id_estudiante"],
    "matriculas": ["id_matricula"],
    "calificaciones": ["id_matricula"],  # 1:1 con matriculas según el diccionario
}

# (tabla_hija, columna_hija, tabla_padre, columna_padre, nota)
RELACIONES = [
    ("asignaturas", "id_programa", "programas", "id_programa", ""),
    ("estudiantes", "id_programa", "programas", "id_programa", ""),
    ("estudiantes", "periodo_ingreso", "periodos", "id_periodo",
     "Informativo: el catálogo de periodos puede no incluir cohortes históricas."),
    ("matriculas", "id_estudiante", "estudiantes", "id_estudiante", ""),
    ("matriculas", "id_asignatura", "asignaturas", "id_asignatura", ""),
    ("matriculas", "id_docente", "docentes", "id_docente", ""),
    ("matriculas", "periodo", "periodos", "id_periodo", "Comparación del valor crudo, sin normalizar."),
    ("calificaciones", "id_matricula", "matriculas", "id_matricula", ""),
]

# Dominios declarados en el diccionario de datos
DOMINIOS: Dict[tuple, set] = {
    ("docentes", "vinculacion"): {"Planta", "Cátedra", "Ocasional"},
    ("estudiantes", "estado"): {"Activo", "Inactivo", "Pérdida de calidad de estudiante"},
    ("matriculas", "estado"): {"Activa", "Retirada", "Cancelada"},
    ("calificaciones", "aprobada"): {"True", "False"},
    # Supuestos (no definidos en el diccionario, documentados en el reporte):
    ("estudiantes", "estrato"): {"1", "2", "3", "4", "5", "6"},          # estratos Colombia
    ("estudiantes", "tipo_documento"): {"CC", "TI", "CE", "PA", "PEP", "PPT", "RC"},
}
DOMINIOS_SUPUESTOS = {("estudiantes", "estrato"), ("estudiantes", "tipo_documento")}

COLUMNAS_NOTA = ["corte1", "corte2", "corte3", "nota_final"]
NOTA_MIN, NOTA_MAX, NOTA_APROBACION = 0.0, 5.0, 3.0

COLUMNAS_FECHA = {
    "programas": ["fecha_modificacion"],
    "periodos": ["fecha_inicio", "fecha_fin", "fecha_modificacion"],
    "asignaturas": ["fecha_modificacion"],
    "docentes": ["fecha_modificacion"],
    "estudiantes": ["fecha_nacimiento", "fecha_modificacion"],
    "matriculas": ["fecha_matricula", "fecha_modificacion"],
    "calificaciones": ["fecha_modificacion"],
}

RE_CORREO = re.compile(r"^[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}$")
RE_CELULAR_CO = re.compile(r"^3\d{9}$")          # celular colombiano: 10 dígitos, inicia en 3
RE_DOCUMENTO = re.compile(r"^\d{6,10}$")          # CC/TI numéricos de 6 a 10 dígitos
RE_PERIODO = re.compile(r"^\d{4}-[12]$")          # formato canónico AAAA-S
RE_FECHA = re.compile(r"^\d{4}-\d{2}-\d{2}$")
RE_FECHA_HORA = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}$")
TOKENS_NULOS = {"null", "none", "nan", "n/a", "na", "-", "sin dato", "nulo"}

EDAD_MIN, EDAD_MAX = 14, 80   # supuesto de plausibilidad para educación superior
TOLERANCIA_PROMEDIO = 0.05     # tolerancia nota_final vs promedio de cortes


# ---------------------------------------------------------------------------
# Estructura de hallazgos
# ---------------------------------------------------------------------------
@dataclass
class Hallazgo:
    seccion: str
    tabla: str
    regla: str
    afectados: int
    total: int
    severidad: str  # ALTA / MEDIA / BAJA / INFO
    ejemplos: Optional[pd.DataFrame] = None
    nota: str = ""

    @property
    def porcentaje(self) -> float:
        return 100.0 * self.afectados / self.total if self.total else 0.0


@dataclass
class Reporte:
    max_ejemplos: int
    hallazgos: List[Hallazgo] = field(default_factory=list)
    lineas: List[str] = field(default_factory=list)

    def md(self, texto: str = "") -> None:
        self.lineas.append(texto)

    def registrar(self, seccion: str, tabla: str, regla: str, mascara_o_df, total: int,
                  severidad: str, df: Optional[pd.DataFrame] = None,
                  columnas: Optional[List[str]] = None, nota: str = "") -> Hallazgo:
        """Registra un hallazgo a partir de una máscara booleana sobre df o de un DataFrame ya filtrado."""
        if isinstance(mascara_o_df, pd.Series) and df is not None:
            filas = df[mascara_o_df.fillna(False).astype(bool)]
        else:
            filas = mascara_o_df
        ejemplos = None
        if len(filas):
            ejemplos = filas[columnas] if columnas else filas
            ejemplos = ejemplos.head(self.max_ejemplos)
        h = Hallazgo(seccion, tabla, regla, int(len(filas)), int(total), severidad, ejemplos, nota)
        self.hallazgos.append(h)
        return h


# ---------------------------------------------------------------------------
# Utilidades
# ---------------------------------------------------------------------------
def df_a_markdown(df: pd.DataFrame) -> str:
    """Tabla Markdown sin depender de 'tabulate'."""
    if df is None or df.empty:
        return "_(sin filas)_"
    cols = [str(c) for c in df.columns]
    def celda(v) -> str:
        s = "" if v is None else str(v)
        s = s.replace("|", "\\|").replace("\n", " ")
        return f"`{s}`" if (s != s.strip() or s == "") else s  # hace visibles espacios/vacíos
    out = ["| " + " | ".join(cols) + " |", "|" + "---|" * len(cols)]
    for _, fila in df.iterrows():
        out.append("| " + " | ".join(celda(v) for v in fila.values) + " |")
    return "\n".join(out)


def es_vacio(s: pd.Series) -> pd.Series:
    return s.isna() | (s.astype(str).str.strip() == "")


def a_numero(s: pd.Series) -> pd.Series:
    return pd.to_numeric(s.where(~es_vacio(s)), errors="coerce")


def a_fecha(s: pd.Series) -> pd.Series:
    return pd.to_datetime(s.where(~es_vacio(s)), errors="coerce", format="mixed") \
        if _pandas_soporta_mixed() else pd.to_datetime(s.where(~es_vacio(s)), errors="coerce")


def _pandas_soporta_mixed() -> bool:
    try:
        return int(pd.__version__.split(".")[0]) >= 2
    except ValueError:
        return False


def tipo_semantico(s: pd.Series) -> str:
    """Infere el tipo 'real' de una columna leída como texto (ignora vacíos)."""
    v = s[~es_vacio(s)].astype(str).str.strip()
    if v.empty:
        return "vacía"
    n = len(v)
    def proporcion(mask: pd.Series) -> float:
        return mask.sum() / n
    if proporcion(v.isin(["True", "False", "true", "false"])) == 1:
        return "booleano"
    if proporcion(v.str.fullmatch(r"-?\d+")) == 1:
        return "entero"
    if proporcion(v.str.fullmatch(r"-?\d+(\.\d+)?")) == 1:
        return "decimal"
    if proporcion(v.str.fullmatch(RE_FECHA_HORA.pattern)) == 1:
        return "fecha-hora"
    if proporcion(v.str.fullmatch(RE_FECHA.pattern)) == 1:
        return "fecha"
    num = proporcion(v.str.fullmatch(r"-?\d+(\.\d+)?"))
    coma = proporcion(v.str.fullmatch(r"-?\d+,\d+"))
    if num + coma >= 0.9:
        return f"decimal mixto ({100 * coma:.2f}% con coma decimal, {max(0.0, 100 * (1 - num - coma)):.2f}% otro texto)"
    return "texto"


def cargar_csvs(data_dir: Path) -> Dict[str, pd.DataFrame]:
    archivos = sorted(data_dir.glob("*.csv"))
    if not archivos:
        raise FileNotFoundError(f"No se encontraron archivos .csv en {data_dir.resolve()}")
    tablas: Dict[str, pd.DataFrame] = {}
    for ruta in archivos:
        try:
            # dtype=str + keep_default_na=False: auditar el valor tal como viene en el archivo
            tablas[ruta.stem] = pd.read_csv(ruta, dtype=str, keep_default_na=False, encoding="utf-8")
            LOG.info("Cargado %s: %d filas x %d columnas", ruta.name, *tablas[ruta.stem].shape)
        except Exception as exc:  # noqa: BLE001 - se reporta y se continúa con el resto
            LOG.error("No se pudo leer %s: %s", ruta.name, exc)
    return tablas


# ---------------------------------------------------------------------------
# 1. Perfilado
# ---------------------------------------------------------------------------
def seccion_perfilado(tablas: Dict[str, pd.DataFrame], data_dir: Path, rep: Reporte) -> None:
    rep.md("## 1. Perfilado: filas, columnas y tipos de datos")
    resumen = pd.DataFrame([
        {"tabla": t, "filas": len(df), "columnas": df.shape[1],
         "tamaño_kb": round((data_dir / f"{t}.csv").stat().st_size / 1024, 1)}
        for t, df in tablas.items()
    ])
    rep.md(df_a_markdown(resumen))
    rep.md()
    for t, df in tablas.items():
        inferido = pd.read_csv(data_dir / f"{t}.csv", encoding="utf-8")  # tipos que pandas inferiría
        filas = []
        for c in df.columns:
            filas.append({
                "columna": c,
                "dtype_pandas": str(inferido[c].dtype),
                "tipo_semantico": tipo_semantico(df[c]),
                "valores_distintos": df[c].nunique(),
                "ejemplo": df[c][~es_vacio(df[c])].iloc[0] if (~es_vacio(df[c])).any() else "",
            })
        rep.md(f"### `{t}` ({len(df):,} filas × {df.shape[1]} columnas)")
        rep.md(df_a_markdown(pd.DataFrame(filas)))
        rep.md()


# ---------------------------------------------------------------------------
# 2. Nulos
# ---------------------------------------------------------------------------
def seccion_nulos(tablas: Dict[str, pd.DataFrame], rep: Reporte) -> None:
    rep.md("## 2. Valores nulos y vacíos por columna")
    rep.md("Se cuenta como nulo: celda vacía, solo espacios, o tokens tipo `null`, `NaN`, `N/A`.")
    filas = []
    for t, df in tablas.items():
        for c in df.columns:
            s = df[c].astype(str)
            vacio = (s == "").sum()
            solo_esp = ((s != "") & (s.str.strip() == "")).sum()
            token = s.str.strip().str.lower().isin(TOKENS_NULOS).sum()
            total = vacio + solo_esp + token
            filas.append({"tabla": t, "columna": c, "vacíos": vacio, "solo_espacios": solo_esp,
                          "token_nulo": token, "total_nulos": total,
                          "%": round(100 * total / len(df), 2) if len(df) else 0})
            if total:
                pk = CLAVES_PRIMARIAS.get(t, [])
                mask = (s.str.strip() == "") | s.str.strip().str.lower().isin(TOKENS_NULOS)
                rep.registrar("2. Nulos", t, f"`{c}` nulo/vacío", mask, len(df), "MEDIA", df,
                              list(dict.fromkeys(pk + [c])))
    tabla = pd.DataFrame(filas)
    con_nulos = tabla[tabla.total_nulos > 0]
    rep.md(f"Columnas auditadas: {len(tabla)}. Columnas con nulos: **{len(con_nulos)}**.")
    rep.md()
    rep.md(df_a_markdown(con_nulos) if len(con_nulos) else "_Ninguna columna con nulos._")
    rep.md()


# ---------------------------------------------------------------------------
# 3. Duplicados
# ---------------------------------------------------------------------------
def seccion_duplicados(tablas: Dict[str, pd.DataFrame], rep: Reporte) -> None:
    rep.md("## 3. Duplicados")
    filas = []
    for t, df in tablas.items():
        pk = [c for c in CLAVES_PRIMARIAS.get(t, []) if c in df.columns]
        exactos = df.duplicated(keep="first")
        n_exactos = int(exactos.sum())
        n_pk = 0
        if pk:
            dup_pk_todas = df.duplicated(subset=pk, keep=False)
            n_pk = int(df.duplicated(subset=pk, keep="first").sum())
            n_claves = df.loc[dup_pk_todas, pk].drop_duplicates().shape[0]
            # Duplicados por PK que NO son copia exacta = versiones en conflicto
            grupos = df[dup_pk_todas]
            conflicto = grupos.drop_duplicates().duplicated(subset=pk, keep=False)
            claves_conflicto = grupos.drop_duplicates()[conflicto][pk].drop_duplicates()
        filas.append({"tabla": t, "clave": ", ".join(pk), "filas": len(df),
                      "dup_exactos (filas sobrantes)": n_exactos,
                      "dup_por_clave (filas sobrantes)": n_pk,
                      "claves_repetidas": n_claves if pk else 0,
                      "claves_con_versiones_distintas": len(claves_conflicto) if pk else 0})
        if n_exactos:
            ej = df[df.duplicated(keep=False)].sort_values(pk or list(df.columns))
            rep.registrar("3. Duplicados", t, "Filas duplicadas exactas", ej, len(df), "ALTA",
                          nota=f"{n_exactos} filas sobrantes (copias exactas).")
        if pk and len(claves_conflicto):
            sub = df.merge(claves_conflicto, on=pk).drop_duplicates()
            cols_dif = [c for c in df.columns if c not in pk and sub.groupby(pk)[c].nunique().gt(1).any()]
            rep.registrar("3. Duplicados", t, f"Misma clave `{', '.join(pk)}` con valores distintos",
                          sub.sort_values(pk), len(df), "ALTA",
                          columnas=pk + cols_dif + (["fecha_modificacion"] if "fecha_modificacion" in df.columns
                                                    and "fecha_modificacion" not in cols_dif else []),
                          nota=f"{len(claves_conflicto)} claves con versiones distintas; columnas que "
                               f"difieren: {', '.join(cols_dif)}. Requiere regla de desempate "
                               f"(p. ej. la última `fecha_modificacion`).")
    rep.md(df_a_markdown(pd.DataFrame(filas)))
    rep.md()
    _duplicados_de_negocio(tablas, rep)


def _uso_en_matriculas(tablas: Dict[str, pd.DataFrame], ids: pd.Series) -> str:
    mat = tablas.get("matriculas")
    if mat is None:
        return ""
    con = ids[ids.isin(set(mat["id_estudiante"]))].nunique()
    return f" De esos {ids.nunique()} IDs, {con} tienen matrículas y {ids.nunique() - con} no tienen ninguna."


def _duplicados_de_negocio(tablas: Dict[str, pd.DataFrame], rep: Reporte) -> None:
    """Duplicados lógicos: misma entidad con distinto ID (clave natural repetida)."""
    est = tablas.get("estudiantes")
    if est is not None and {"tipo_documento", "numero_documento"} <= set(est.columns):
        clave = ["tipo_documento", "numero_documento"]
        validos = est[~es_vacio(est["numero_documento"])]
        mask = validos.duplicated(subset=clave, keep=False)
        dup = validos[mask].sort_values(clave + ["id_estudiante"])
        if len(dup):
            rep.registrar("3. Duplicados", "estudiantes",
                          "Mismo documento en varios `id_estudiante` (persona duplicada)", dup, len(est), "ALTA",
                          columnas=["id_estudiante", "tipo_documento", "numero_documento", "nombres",
                                    "apellidos", "correo", "id_programa", "fecha_modificacion"],
                          nota=f"{dup[clave].drop_duplicates().shape[0]} documentos repetidos en {len(dup)} "
                               f"registros. Clave natural (tipo+número de documento) no es única."
                               + _uso_en_matriculas(tablas, dup["id_estudiante"]))
    for t, col in [("estudiantes", "correo"), ("docentes", "correo")]:
        df = tablas.get(t)
        if df is None or col not in df.columns:
            continue
        validos = df[~es_vacio(df[col])]
        dup = validos[validos[col].str.strip().str.lower().duplicated(keep=False)]
        if len(dup):
            pk = CLAVES_PRIMARIAS[t]
            rep.registrar("3. Duplicados", t, f"`{col}` repetido entre registros distintos",
                          dup.sort_values(col), len(df), "MEDIA", columnas=pk + [col],
                          nota=f"{dup[col].nunique()} correos compartidos por {len(dup)} registros.")
    mat = tablas.get("matriculas")
    if mat is not None:
        clave = ["id_estudiante", "id_asignatura", "periodo"]
        sin_dup_pk = mat.drop_duplicates(subset=["id_matricula"])
        dup = sin_dup_pk[sin_dup_pk.duplicated(subset=clave, keep=False)]
        if len(dup):
            rep.registrar("3. Duplicados", "matriculas",
                          "Mismo estudiante + asignatura + periodo en varios `id_matricula`",
                          dup.sort_values(clave), len(mat), "MEDIA",
                          columnas=["id_matricula"] + clave + ["estado"],
                          nota="Puede ser repitencia legítima tras retiro/cancelación o un doble registro; "
                               "el periodo se compara en crudo.")


# ---------------------------------------------------------------------------
# 4. Integridad referencial
# ---------------------------------------------------------------------------
def seccion_integridad(tablas: Dict[str, pd.DataFrame], rep: Reporte) -> None:
    rep.md("## 4. Integridad referencial")
    filas = []
    for hija, col_h, padre, col_p, nota in RELACIONES:
        if hija not in tablas or padre not in tablas:
            LOG.warning("Relación %s.%s -> %s.%s omitida: tabla ausente", hija, col_h, padre, col_p)
            continue
        dh, dp = tablas[hija], tablas[padre]
        claves_padre = set(dp[col_p])
        vacio = es_vacio(dh[col_h])
        huerfano = ~vacio & ~dh[col_h].isin(claves_padre)
        filas.append({"relación": f"{hija}.{col_h} → {padre}.{col_p}",
                      "filas_hija": len(dh), "huérfanos": int(huerfano.sum()),
                      "valores_huérfanos_distintos": dh.loc[huerfano, col_h].nunique(),
                      "nulos (no evaluados)": int(vacio.sum())})
        if huerfano.any():
            valores = dh.loc[huerfano, col_h].value_counts().head(10)
            pk = CLAVES_PRIMARIAS.get(hija, [])
            sev = "INFO" if nota.startswith("Informativo") else "ALTA"
            rep.registrar("4. Integridad referencial", hija, f"`{col_h}` sin padre en `{padre}.{col_p}`",
                          huerfano, len(dh), sev, dh, list(dict.fromkeys(pk + [col_h])),
                          nota=(nota + " " if nota else "") + "Valores: " +
                               ", ".join(f"`{k}` ({v})" for k, v in valores.items()))
    rep.md(df_a_markdown(pd.DataFrame(filas)))
    rep.md()
    _integridad_inversa_y_cruzada(tablas, rep)


def _integridad_inversa_y_cruzada(tablas: Dict[str, pd.DataFrame], rep: Reporte) -> None:
    mat, cal = tablas.get("matriculas"), tablas.get("calificaciones")
    est, asig = tablas.get("estudiantes"), tablas.get("asignaturas")
    if mat is not None and cal is not None:
        sin_cal = ~mat["id_matricula"].isin(set(cal["id_matricula"]))
        rep.registrar("4. Integridad referencial", "matriculas", "Matrícula sin calificación", sin_cal,
                      len(mat), "INFO", mat, ["id_matricula", "periodo", "estado"],
                      nota="Distribución por estado: " + ", ".join(
                          f"{k}={v}" for k, v in mat.loc[sin_cal, "estado"].value_counts().items()))
        m = cal.merge(mat.drop_duplicates("id_matricula")[["id_matricula", "estado"]], on="id_matricula")
        con_nota = m["estado"].isin(["Retirada", "Cancelada"])
        rep.registrar("4. Integridad referencial", "calificaciones",
                      "Calificación de matrícula Retirada/Cancelada", con_nota, len(cal), "MEDIA", m,
                      ["id_matricula", "estado", "nota_final", "aprobada"],
                      nota="Revisar si deben excluirse del cálculo de rendimiento.")
    if mat is not None and est is not None and asig is not None:
        m = (mat.drop_duplicates("id_matricula")
             .merge(est.drop_duplicates("id_estudiante")[["id_estudiante", "id_programa"]]
                    .rename(columns={"id_programa": "programa_estudiante"}), on="id_estudiante")
             .merge(asig[["id_asignatura", "id_programa"]]
                    .rename(columns={"id_programa": "programa_asignatura"}), on="id_asignatura"))
        cruzado = (~es_vacio(m["programa_estudiante"])) & (m["programa_estudiante"] != m["programa_asignatura"])
        rep.registrar("4. Integridad referencial", "matriculas",
                      "Asignatura de un programa distinto al del estudiante", cruzado, len(mat), "BAJA", m,
                      ["id_matricula", "id_estudiante", "programa_estudiante", "id_asignatura",
                       "programa_asignatura"],
                      nota="Puede ser electiva/transversal legítima; confirmar regla de negocio.")


# ---------------------------------------------------------------------------
# 5. Dominio
# ---------------------------------------------------------------------------
def seccion_dominio(tablas: Dict[str, pd.DataFrame], rep: Reporte, hoy: date) -> None:
    rep.md("## 5. Inconsistencias de dominio")
    rep.md(f"Fecha de referencia para 'fecha futura': **{hoy.isoformat()}**.")
    rep.md()
    _dominio_notas(tablas, rep)
    _dominio_catalogos(tablas, rep)
    _dominio_fechas(tablas, rep, hoy)
    _dominio_formatos(tablas, rep)
    _dominio_espacios(tablas, rep)
    _dominio_numericos(tablas, rep)
    reglas = [h for h in rep.hallazgos if h.seccion == "5. Dominio"]
    espacios = [h for h in reglas if "espacios" in h.regla]
    tabla = pd.DataFrame([{"tabla": h.tabla, "regla": h.regla, "afectados": h.afectados,
                           "%": round(h.porcentaje, 2), "resultado": "HALLAZGO" if h.afectados else "OK"}
                          for h in reglas if h not in espacios])
    rep.md(df_a_markdown(tabla))
    rep.md()
    rep.md(f"Espacios en blanco: {len(espacios)} reglas (inicio/fin y dobles) sobre todas las columnas de texto; "
           f"con hallazgos: **{sum(1 for h in espacios if h.afectados)}**.")
    rep.md()


def _dominio_notas(tablas: Dict[str, pd.DataFrame], rep: Reporte) -> None:
    cal = tablas.get("calificaciones")
    if cal is None:
        return
    n = len(cal)
    base = ["id_matricula"]
    for c in [c for c in COLUMNAS_NOTA if c in cal.columns]:
        crudo = cal[c].astype(str).str.strip()
        num = a_numero(cal[c])
        coma = crudo.str.fullmatch(r"-?\d+,\d+")
        no_num = ~es_vacio(cal[c]) & num.isna() & ~coma
        fuera = num.notna() & ((num < NOTA_MIN) | (num > NOTA_MAX))
        rep.registrar("5. Dominio", "calificaciones", f"`{c}` con coma decimal (`3,5`)", coma, n, "MEDIA",
                      cal, base + [c], nota="Recuperable con normalización `,`→`.`.")
        rep.registrar("5. Dominio", "calificaciones", f"`{c}` no numérico", no_num, n, "ALTA", cal, base + [c])
        extra = ""
        if c == "nota_final" and fuera.any():
            extra = ". `aprobada` en esos registros: " + ", ".join(
                f"{k}={v}" for k, v in cal.loc[fuera, "aprobada"].value_counts().items()) + \
                    " (posible escala 0-50 en `50.0`; `-1.0` parece código centinela)"
        rep.registrar("5. Dominio", "calificaciones", f"`{c}` fuera de [0.0, 5.0]", fuera, n, "ALTA", cal,
                      base + ((["corte1", "corte2", "corte3", c, "aprobada"]) if c == "nota_final" else [c]),
                      nota=_resumen_valores(cal.loc[fuera, c]) + extra)

    # nota_final interpretada tolerando coma decimal para comparar con 'aprobada'
    nf = a_numero(cal["nota_final"].astype(str).str.replace(",", ".", regex=False))
    aprob = cal["aprobada"].astype(str).str.strip()
    esperado = (nf >= NOTA_APROBACION).map({True: "True", False: "False"})
    comparable = nf.between(NOTA_MIN, NOTA_MAX) & aprob.isin(["True", "False"])
    discrepa = comparable & (aprob != esperado)
    rep.registrar("5. Dominio", "calificaciones", "`aprobada` no coincide con `nota_final >= 3.0`",
                  discrepa, n, "ALTA", cal, base + ["nota_final", "aprobada"],
                  nota="Solo se evalúan notas válidas en [0,5]. " + ", ".join(
                      f"{a} con nota {'≥' if a == 'False' else '<'} 3.0: {int((discrepa & (aprob == a)).sum())}"
                      for a in ["True", "False"]))
    sin_nf = es_vacio(cal["nota_final"]) & ~es_vacio(cal["aprobada"])
    rep.registrar("5. Dominio", "calificaciones", "`aprobada` informado pero `nota_final` vacía", sin_nf, n,
                  "MEDIA", cal, base + ["corte1", "corte2", "corte3", "nota_final", "aprobada"])

    cortes = cal[["corte1", "corte2", "corte3"]].apply(lambda s: a_numero(s.str.replace(",", ".", regex=False)))
    prom = cortes.mean(axis=1).round(1)
    validos = cortes.apply(lambda s: s.between(NOTA_MIN, NOTA_MAX)).all(axis=1) & nf.between(NOTA_MIN, NOTA_MAX)
    difiere = validos & ((nf - prom).abs() > TOLERANCIA_PROMEDIO)
    ej = cal.assign(promedio_cortes=prom)
    rep.registrar("5. Dominio", "calificaciones",
                  "`nota_final` difiere del promedio simple de los cortes (> 0.05)", difiere, n, "MEDIA", ej,
                  base + ["corte1", "corte2", "corte3", "promedio_cortes", "nota_final", "aprobada"],
                  nota="SUPUESTO: el diccionario no define ponderación. En el resto de registros "
                       "nota_final = round(promedio de cortes, 1), por eso se usa como referencia.")


def _resumen_valores(s: pd.Series, top: int = 8) -> str:
    if s.empty:
        return ""
    vc = s.value_counts().head(top)
    return "Valores: " + ", ".join(f"`{k}` ({v})" for k, v in vc.items())


def _dominio_catalogos(tablas: Dict[str, pd.DataFrame], rep: Reporte) -> None:
    for (t, c), permitidos in DOMINIOS.items():
        df = tablas.get(t)
        if df is None or c not in df.columns:
            continue
        s = df[c].astype(str)
        fuera = ~es_vacio(df[c]) & ~s.isin(permitidos)
        dist = s.value_counts()
        sup = " SUPUESTO de dominio (no definido en el diccionario)." if (t, c) in DOMINIOS_SUPUESTOS else ""
        rep.registrar("5. Dominio", t, f"`{c}` fuera de {sorted(permitidos)}", fuera, len(df), "ALTA", df,
                      CLAVES_PRIMARIAS[t] + [c],
                      nota=(_resumen_valores(s[fuera]) + "." if fuera.any() else "") + sup +
                           " Distribución observada: " + ", ".join(f"{k}={v}" for k, v in dist.items()))
    # Formato de periodo académico (AAAA-1 / AAAA-2)
    for t, c in [("matriculas", "periodo"), ("estudiantes", "periodo_ingreso"), ("periodos", "id_periodo")]:
        df = tablas.get(t)
        if df is None or c not in df.columns:
            continue
        mal = ~es_vacio(df[c]) & ~df[c].astype(str).str.fullmatch(RE_PERIODO.pattern)
        rep.registrar("5. Dominio", t, f"`{c}` con formato distinto a `AAAA-S` (ej. `2026-1`)", mal, len(df),
                      "ALTA", df, CLAVES_PRIMARIAS[t] + [c], nota=_resumen_valores(df.loc[mal, c]))


def _dominio_fechas(tablas: Dict[str, pd.DataFrame], rep: Reporte, hoy: date) -> None:
    limite = pd.Timestamp(hoy) + pd.Timedelta(days=1)  # todo lo posterior al final del día de referencia
    fechas: Dict[tuple, pd.Series] = {}
    for t, cols in COLUMNAS_FECHA.items():
        df = tablas.get(t)
        if df is None:
            continue
        for c in [c for c in cols if c in df.columns]:
            f = a_fecha(df[c])
            fechas[(t, c)] = f
            patron = RE_FECHA_HORA if c == "fecha_modificacion" else RE_FECHA
            mal_formato = ~es_vacio(df[c]) & ~df[c].astype(str).str.fullmatch(patron.pattern)
            invalida = ~es_vacio(df[c]) & f.isna()
            futura = f >= limite
            pk = CLAVES_PRIMARIAS[t]
            rep.registrar("5. Dominio", t, f"`{c}` con formato distinto a ISO", mal_formato, len(df), "MEDIA",
                          df, pk + [c], nota=_resumen_valores(df.loc[mal_formato, c]))
            rep.registrar("5. Dominio", t, f"`{c}` no parseable como fecha", invalida, len(df), "ALTA", df,
                          pk + [c])
            if c not in ("fecha_inicio", "fecha_fin"):  # periodos planificados pueden ser futuros
                rep.registrar("5. Dominio", t, f"`{c}` en el futuro (> {hoy})", futura, len(df), "ALTA", df,
                              pk + [c], nota=_resumen_valores(df.loc[futura, c]))

    per = tablas.get("periodos")
    if per is not None:
        ini, fin = fechas[("periodos", "fecha_inicio")], fechas[("periodos", "fecha_fin")]
        rep.registrar("5. Dominio", "periodos", "`fecha_inicio` > `fecha_fin`", ini > fin, len(per), "ALTA",
                      per, ["id_periodo", "fecha_inicio", "fecha_fin"])

    est = tablas.get("estudiantes")
    if est is not None:
        fn = fechas[("estudiantes", "fecha_nacimiento")]
        edad = (pd.Timestamp(hoy) - fn).dt.days / 365.25
        rara = fn.notna() & ((edad < EDAD_MIN) | (edad > EDAD_MAX))
        rep.registrar("5. Dominio", "estudiantes", f"Edad fuera de [{EDAD_MIN}, {EDAD_MAX}] años", rara, len(est),
                      "MEDIA", est.assign(edad=edad.round(1)), ["id_estudiante", "fecha_nacimiento", "edad"],
                      nota="SUPUESTO de plausibilidad para pregrado.")
        if "tipo_documento" in est.columns:
            ti_adulto = (est["tipo_documento"] == "TI") & (edad >= 18)
            cc_menor = (est["tipo_documento"] == "CC") & edad.between(0, 18, inclusive="left")  # excluye fechas futuras
            rep.registrar("5. Dominio", "estudiantes", "Tipo de documento incoherente con la edad (TI ≥18 / CC <18)",
                          ti_adulto | cc_menor, len(est), "BAJA", est.assign(edad=edad.round(1)),
                          ["id_estudiante", "tipo_documento", "fecha_nacimiento", "edad"],
                          nota="Edad calculada a la fecha de referencia; puede reflejar documentos no actualizados.")

    mat = tablas.get("matriculas")
    if mat is not None and per is not None:
        m = mat.assign(_fm=fechas[("matriculas", "fecha_matricula")],
                       _fmod=fechas[("matriculas", "fecha_modificacion")])
        m = m.merge(per.assign(_ini=fechas[("periodos", "fecha_inicio")], _fin=fechas[("periodos", "fecha_fin")])
                    [["id_periodo", "_ini", "_fin", "fecha_inicio", "fecha_fin"]],
                    left_on="periodo", right_on="id_periodo", how="left")
        despues_fin = m["_fm"].notna() & m["_fin"].notna() & (m["_fm"] > m["_fin"])
        rep.registrar("5. Dominio", "matriculas", "`fecha_matricula` posterior al fin del periodo", despues_fin,
                      len(mat), "MEDIA", m, ["id_matricula", "periodo", "fecha_matricula", "fecha_fin"])
        mod_antes = m["_fm"].notna() & m["_fmod"].notna() & (m["_fmod"] < m["_fm"])
        rep.registrar("5. Dominio", "matriculas", "`fecha_modificacion` anterior a `fecha_matricula`", mod_antes,
                      len(mat), "MEDIA", m, ["id_matricula", "fecha_matricula", "fecha_modificacion"])


def _dominio_formatos(tablas: Dict[str, pd.DataFrame], rep: Reporte) -> None:
    reglas: List[tuple] = [
        ("estudiantes", "correo", RE_CORREO, "correo con formato inválido", "MEDIA"),
        ("docentes", "correo", RE_CORREO, "correo con formato inválido", "MEDIA"),
        ("estudiantes", "telefono", RE_CELULAR_CO, "teléfono no es celular CO de 10 dígitos (3XXXXXXXXX)", "MEDIA"),
        ("estudiantes", "numero_documento", RE_DOCUMENTO, "número de documento no numérico de 6-10 dígitos", "ALTA"),
    ]
    for t, c, patron, desc, sev in reglas:
        df = tablas.get(t)
        if df is None or c not in df.columns:
            continue
        mal = ~es_vacio(df[c]) & ~df[c].astype(str).str.fullmatch(patron.pattern)
        rep.registrar("5. Dominio", t, f"`{c}`: {desc}", mal, len(df), sev, df, CLAVES_PRIMARIAS[t] + [c],
                      nota="Los vacíos se reportan en la sección 2.")
    # Variantes de capitalización en nombres (misma persona escrita distinto)
    est = tablas.get("estudiantes")
    if est is not None:
        for c in ["nombres", "apellidos"]:
            s = est[c].astype(str)
            mayus = (s.str.len() > 1) & (s == s.str.upper()) & s.str.contains(r"[A-Za-zÁÉÍÓÚÑáéíóúñ]")
            rep.registrar("5. Dominio", "estudiantes", f"`{c}` totalmente en MAYÚSCULAS (formato inconsistente)",
                          mayus, len(est), "BAJA", est, ["id_estudiante", c])


def _dominio_espacios(tablas: Dict[str, pd.DataFrame], rep: Reporte) -> None:
    for t, df in tablas.items():
        for c in df.columns:
            s = df[c].astype(str)
            bordes = (s != s.str.strip()) & (s.str.strip() != "")
            dobles = s.str.contains(r"\s{2,}", regex=True) & ~bordes
            pk = CLAVES_PRIMARIAS.get(t, [])
            rep.registrar("5. Dominio", t, f"`{c}` con espacios al inicio/fin", bordes, len(df), "MEDIA", df,
                          list(dict.fromkeys(pk + [c])))
            rep.registrar("5. Dominio", t, f"`{c}` con espacios internos repetidos", dobles, len(df), "BAJA", df,
                          list(dict.fromkeys(pk + [c])))


def _dominio_numericos(tablas: Dict[str, pd.DataFrame], rep: Reporte) -> None:
    reglas = [("calificaciones", "inasistencias", 0, None), ("asignaturas", "creditos", 1, None),
              ("asignaturas", "semestre", 1, 12)]
    for t, c, minimo, maximo in reglas:
        df = tablas.get(t)
        if df is None or c not in df.columns:
            continue
        num = a_numero(df[c])
        no_entero = ~es_vacio(df[c]) & ~df[c].astype(str).str.strip().str.fullmatch(r"-?\d+")
        fuera = num.notna() & ((num < minimo) | ((num > maximo) if maximo is not None else False))
        rango = f"[{minimo}, {maximo if maximo is not None else '∞'})"
        rep.registrar("5. Dominio", t, f"`{c}` no entero", no_entero, len(df), "ALTA", df,
                      CLAVES_PRIMARIAS[t] + [c])
        rep.registrar("5. Dominio", t, f"`{c}` fuera de {rango}", fuera, len(df), "ALTA", df,
                      CLAVES_PRIMARIAS[t] + [c], nota=_resumen_valores(df.loc[fuera, c]))


# ---------------------------------------------------------------------------
# Render del reporte
# ---------------------------------------------------------------------------
def render_hallazgos(rep: Reporte) -> None:
    activos = [h for h in rep.hallazgos if h.afectados > 0]
    orden = {"ALTA": 0, "MEDIA": 1, "BAJA": 2, "INFO": 3}
    rep.md("## 6. Detalle de hallazgos con ejemplos")
    rep.md(f"Ejemplos limitados a {rep.max_ejemplos} filas por regla.")
    rep.md()
    for h in sorted(activos, key=lambda x: (x.seccion, orden[x.severidad], -x.afectados)):
        rep.md(f"### [{h.severidad}] {h.tabla}: {h.regla}")
        rep.md(f"- Afectados: **{h.afectados:,}** de {h.total:,} ({h.porcentaje:.2f} %)")
        if h.nota:
            rep.md(f"- Nota: {h.nota}")
        rep.md()
        rep.md(df_a_markdown(h.ejemplos))
        rep.md()


def render_resumen(rep: Reporte) -> List[str]:
    activos = [h for h in rep.hallazgos if h.afectados > 0]
    limpios = [h for h in rep.hallazgos if h.afectados == 0]
    orden = {"ALTA": 0, "MEDIA": 1, "BAJA": 2, "INFO": 3}
    out = ["## Resumen ejecutivo",
           f"- Reglas evaluadas: **{len(rep.hallazgos)}** | con hallazgos: **{len(activos)}** | "
           f"sin hallazgos: **{len(limpios)}**",
           "- Por severidad: " + ", ".join(
               f"{s}={sum(1 for h in activos if h.severidad == s)}" for s in orden), ""]
    tabla = pd.DataFrame([{"sev": h.severidad, "sección": h.seccion, "tabla": h.tabla, "regla": h.regla,
                           "afectados": h.afectados, "%": round(h.porcentaje, 2)}
                          for h in sorted(activos, key=lambda x: (orden[x.severidad], x.seccion, -x.afectados))])
    out.append(df_a_markdown(tabla))
    out.append("")
    return out


def render_supuestos() -> List[str]:
    return [
        "## Supuestos y limitaciones",
        "- Los CSV se leen como texto (`dtype=str`) para auditar el valor crudo; ninguna corrección se aplica.",
        "- `estrato` ∈ {1..6} y `tipo_documento` ∈ {CC, TI, CE, PA, PEP, PPT, RC} son supuestos "
        "(el diccionario no los define).",
        f"- Teléfono válido = celular colombiano `3XXXXXXXXX`; documento = 6 a 10 dígitos; edad plausible "
        f"{EDAD_MIN}-{EDAD_MAX} años.",
        "- La comparación `nota_final` vs cortes usa promedio simple porque el diccionario no define "
        "ponderación; se reporta como hallazgo a validar, no como error confirmado.",
        "- Los periodos se comparan en crudo en la sección 4; formatos como `2026 1` o `2026-I` aparecen como "
        "huérfanos y también en la regla de formato de la sección 5 (es el mismo problema visto desde dos "
        "reglas).",
        "- Este reporte audita los CSV; la entrega final debe extraer vía API (los datos deberían ser los mismos).",
        "",
    ]


def construir_reporte(data_dir: Path, hoy: date, max_ejemplos: int) -> str:
    tablas = cargar_csvs(data_dir)
    rep = Reporte(max_ejemplos=max_ejemplos)
    seccion_perfilado(tablas, data_dir, rep)
    seccion_nulos(tablas, rep)
    seccion_duplicados(tablas, rep)
    seccion_integridad(tablas, rep)
    seccion_dominio(tablas, rep, hoy)
    render_hallazgos(rep)
    encabezado = [
        "# Reporte de auditoría de calidad de datos",
        f"- Generado: {datetime.now().isoformat(timespec='seconds')}",
        f"- Origen: `{data_dir}` ({len(tablas)} archivos CSV: {', '.join(tablas)})",
        f"- Fecha de referencia: {hoy.isoformat()}",
        "- Modo: solo lectura (no se modificó ningún dato)",
        "",
    ]
    return "\n".join(encabezado + render_resumen(rep) + render_supuestos() + rep.lineas) + "\n"


def parse_args(argv: Optional[List[str]] = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(description="Auditoría de calidad de data/*.csv (solo lectura).")
    p.add_argument("--data-dir", type=Path, default=Path(__file__).resolve().parent / "data",
                   help="Carpeta con los CSV (por defecto ./data junto al script).")
    p.add_argument("--output", type=Path, default=Path("reporte_calidad.md"),
                   help="Ruta del reporte Markdown (por defecto reporte_calidad.md).")
    p.add_argument("--fecha-referencia", type=lambda s: datetime.strptime(s, "%Y-%m-%d").date(),
                   default=date.today(), help="Fecha 'hoy' para detectar fechas futuras (AAAA-MM-DD).")
    p.add_argument("--max-ejemplos", type=int, default=5, help="Filas de ejemplo por hallazgo.")
    p.add_argument("--quiet", action="store_true", help="No imprimir el reporte completo en consola.")
    return p.parse_args(argv)


def main(argv: Optional[List[str]] = None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s | %(levelname)s | %(name)s | %(message)s")
    args = parse_args(argv)
    try:
        reporte = construir_reporte(args.data_dir, args.fecha_referencia, args.max_ejemplos)
    except FileNotFoundError as exc:
        LOG.error("%s", exc)
        return 1
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(reporte, encoding="utf-8")
    if not args.quiet:
        try:
            print(reporte)
        except UnicodeEncodeError:  # consolas Windows sin UTF-8
            sys.stdout.buffer.write(reporte.encode("utf-8", errors="replace"))
    LOG.info("Reporte escrito en %s", args.output.resolve())
    return 0


if __name__ == "__main__":
    sys.exit(main())

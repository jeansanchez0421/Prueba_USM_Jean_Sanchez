"""Análisis de negocio sobre la capa Oro (data_lake/gold/universidad.duckdb).

Responde con evidencia numérica:
  1. Deserción por cohorte, por programa y total institucional (definición explícita).
  2. Pregunta 5a: asignaturas con mayor reprobación y en qué periodos.
  3. Pregunta 5b: perfiles con mayor riesgo de deserción y variables que lo anticipan.
  4. Revisión rápida de calidad (cuarentena y notas faltantes).

Solo lectura: abre la base DuckDB en modo read_only y no modifica ninguna capa.

Uso:
    python -m src.analisis_negocio
    python -m src.analisis_negocio --db data_lake/gold/universidad.duckdb --output docs/resultados_analisis_negocio.md
"""
from __future__ import annotations

import argparse
import sys
from datetime import datetime
from pathlib import Path
from typing import List, Optional

import duckdb
import numpy as np
import pandas as pd

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from src.config import PROJECT_ROOT  # noqa: E402

MIN_CALIFICADOS = 30  # umbral de volumen para que una tasa de reprobación sea comparable


# ---------------------------------------------------------------------------
# Utilidades de salida
# ---------------------------------------------------------------------------
class Reporte:
    def __init__(self) -> None:
        self.lineas: List[str] = []

    def __call__(self, texto: str = "") -> None:
        self.lineas.append(texto)

    def tabla(self, df: pd.DataFrame) -> None:
        if df is None or df.empty:
            self("_(sin filas)_")
            self()
            return
        cols = [str(c) for c in df.columns]
        self("| " + " | ".join(cols) + " |")
        self("|" + "|".join("---:" if pd.api.types.is_numeric_dtype(df[c]) else "---" for c in df.columns) + "|")
        for fila in df.itertuples(index=False):
            self("| " + " | ".join(_fmt(v) for v in fila) + " |")
        self()

    def texto(self) -> str:
        return "\n".join(self.lineas) + "\n"


def _fmt(v) -> str:
    if v is None or (isinstance(v, float) and pd.isna(v)):
        return ""
    if isinstance(v, (bool, np.bool_)):
        return "Sí" if v else "No"
    if isinstance(v, float):
        return f"{v:,.2f}"
    if isinstance(v, int):
        return f"{v:,}"
    return str(v).replace("|", "\\|")


def q(con: duckdb.DuckDBPyConnection, sql: str, params: Optional[list] = None) -> pd.DataFrame:
    return con.execute(sql, params or []).df()


def _z(tasa_pct: pd.Series, n: pd.Series, p0_pct: float) -> pd.Series:
    """z de una proporción frente a la tasa institucional p0 (aproximación normal a la binomial)."""
    p0 = p0_pct / 100
    return ((tasa_pct / 100 - p0) / np.sqrt(p0 * (1 - p0) / n)).round(2)


# ---------------------------------------------------------------------------
# Base analítica por estudiante (reutilizada en 1 y 3)
# ---------------------------------------------------------------------------
SQL_BASE_ESTUDIANTE = """
CREATE OR REPLACE TEMP TABLE base_estudiante AS
WITH periodos_obs AS (                -- periodos con matrícula registrada (ventana observada)
    SELECT DISTINCT p.sk_periodo, p.id_periodo, p.orden
    FROM fact_matricula f JOIN dim_periodo p USING (sk_periodo)
),
ultimo AS (SELECT max(orden) AS orden_ultimo FROM periodos_obs),
mat AS (
    SELECT f.sk_estudiante, p.id_periodo, p.orden, f.estado, f.id_matricula
    FROM fact_matricula f JOIN dim_periodo p USING (sk_periodo)
),
por_est AS (
    SELECT sk_estudiante,
           count(*)                                              AS matriculas,
           count(DISTINCT id_periodo)                            AS periodos_matriculados,
           min(orden)                                            AS orden_primer_periodo,
           max(orden) FILTER (WHERE estado = 'Activa')           AS orden_ultimo_activo,
           avg(CASE WHEN estado IN ('Retirada','Cancelada') THEN 1.0 ELSE 0.0 END) AS pct_retiro_cancelacion
    FROM mat GROUP BY 1
),
notas AS (
    SELECT c.sk_estudiante,
           avg(c.nota_final)                                         AS promedio_nota,
           avg(c.inasistencias)                                      AS inasistencias_prom,
           avg(CASE WHEN c.aprobada = FALSE THEN 1.0
                    WHEN c.aprobada THEN 0.0 END)                    AS pct_reprobadas
    FROM fact_calificacion c GROUP BY 1
),
-- Variables del PRIMER periodo observado de cada estudiante (antecedente temporal de la deserción)
primer AS (
    SELECT f.sk_estudiante,
           avg(c.nota_final)                                         AS promedio_nota_p1,
           avg(c.inasistencias)                                      AS inasistencias_prom_p1,
           avg(CASE WHEN c.aprobada = FALSE THEN 1.0 WHEN c.aprobada THEN 0.0 END) AS pct_reprobadas_p1,
           avg(CASE WHEN f.estado IN ('Retirada','Cancelada') THEN 1.0 ELSE 0.0 END) AS pct_retiro_cancelacion_p1
    FROM fact_matricula f
    JOIN dim_periodo p USING (sk_periodo)
    JOIN por_est pe ON pe.sk_estudiante = f.sk_estudiante AND pe.orden_primer_periodo = p.orden
    LEFT JOIN fact_calificacion c ON c.id_matricula = f.id_matricula
    GROUP BY 1
)
SELECT e.sk_estudiante, e.cohorte, e.estado, e.estrato, e.rango_edad, e.programa_inferido,
       pr.id_programa, pr.nombre AS programa, pr.modalidad,
       pe.matriculas, pe.periodos_matriculados, pe.pct_retiro_cancelacion,
       n.promedio_nota, n.inasistencias_prom, n.pct_reprobadas,
       p1.promedio_nota_p1, p1.inasistencias_prom_p1, p1.pct_reprobadas_p1, p1.pct_retiro_cancelacion_p1,
       pe.matriculas IS NOT NULL                                     AS tiene_matriculas,
       (pe.matriculas IS NOT NULL
        AND coalesce(pe.orden_ultimo_activo, -1) < (SELECT orden_ultimo FROM ultimo)) AS desertor
FROM dim_estudiante e
JOIN dim_programa pr USING (sk_programa)
LEFT JOIN por_est pe USING (sk_estudiante)
LEFT JOIN notas n USING (sk_estudiante)
LEFT JOIN primer p1 USING (sk_estudiante)
WHERE e.sk_estudiante <> -1
"""


def tasa_por(con, dimension: str, orden: Optional[str] = None) -> pd.DataFrame:
    """Tasa de deserción y distribución de estado por grupo, con z frente a la tasa institucional."""
    df = q(con, f"""
        SELECT {dimension} AS grupo,
               count(*) FILTER (WHERE tiene_matriculas)                         AS estudiantes,
               count(*) FILTER (WHERE desertor)                                 AS desertores,
               round(100.0 * count(*) FILTER (WHERE desertor)
                     / nullif(count(*) FILTER (WHERE tiene_matriculas), 0), 2)  AS tasa_desercion_pct,
               round(100.0 * avg(CASE WHEN estado = 'Activo' THEN 1 ELSE 0 END), 2)   AS pct_activo,
               round(100.0 * avg(CASE WHEN estado = 'Inactivo' THEN 1 ELSE 0 END), 2) AS pct_inactivo,
               round(100.0 * avg(CASE WHEN estado = 'Pérdida de calidad de estudiante' THEN 1 ELSE 0 END), 2)
                                                                                AS pct_perdida_calidad
        FROM base_estudiante GROUP BY 1 ORDER BY {orden or 'tasa_desercion_pct DESC'}""")
    inst = q(con, "SELECT 100.0 * avg(desertor::INT) AS t FROM base_estudiante WHERE tiene_matriculas")["t"].iloc[0]
    df["z_vs_institucional"] = _z(df["tasa_desercion_pct"], df["estudiantes"], float(inst))
    df["grupo"] = df["grupo"].map(lambda g: str(int(g)) if isinstance(g, (float, np.floating)) and not pd.isna(g)
                                  else g)
    return df


# ---------------------------------------------------------------------------
# 1. Deserción
# ---------------------------------------------------------------------------
def seccion_desercion(con, r: Reporte) -> None:
    r("## 1. Deserción por cohorte")
    r("### 1.1 Periodos en `dim_periodo`")
    per = q(con, """
        SELECT p.id_periodo, p.etiqueta, p.es_inferido, p.fecha_inicio, p.fecha_fin, p.esta_cerrado,
               (SELECT count(*) FROM fact_matricula f WHERE f.sk_periodo = p.sk_periodo) AS matriculas,
               (SELECT count(*) FROM dim_estudiante e WHERE e.sk_periodo_ingreso = p.sk_periodo) AS estudiantes_cohorte
        FROM dim_periodo p WHERE p.sk_periodo <> -1 ORDER BY p.orden""")
    per["fecha_inicio"] = per["fecha_inicio"].astype(str).replace({"NaT": "", "None": ""})
    per["fecha_fin"] = per["fecha_fin"].astype(str).replace({"NaT": "", "None": ""})
    r.tabla(per)
    obs = per[per["matriculas"] > 0]["id_periodo"].tolist()
    ultimo = obs[-1]
    r(f"Ventana observada de matrículas: **{', '.join(obs)}**. Último periodo observado: **{ultimo}**. "
      f"Los periodos inferidos ({', '.join(per[per['es_inferido']]['id_periodo'])}) existen solo como cohortes de "
      f"ingreso: no hay matrículas registradas en ellos.")
    r()
    r("### 1.2 Definición operativa")
    r("- **Población:** estudiantes de `dim_estudiante` con al menos una matrícula en `fact_matricula` "
      "(se excluye el miembro desconocido).")
    r(f"- **Desertor:** estudiante que tuvo matrícula en la ventana observada y **no tiene ninguna matrícula en "
      f"estado `Activa` en el último periodo observado ({ultimo})**. Se usa la matrícula (comportamiento) y no el "
      f"campo `estado` (registro administrativo); este último se reporta al lado para contrastar.")
    r("- **Tasa de deserción** = desertores / estudiantes de la población × 100.")
    r("- **Cohorte** = `dim_estudiante.cohorte` (periodo_ingreso normalizado).")
    r()
    con.execute(SQL_BASE_ESTUDIANTE)

    r("### 1.3 Total institucional")
    tot = q(con, """SELECT count(*) AS estudiantes_dim,
                           count(*) FILTER (WHERE tiene_matriculas) AS estudiantes_con_matricula,
                           count(*) FILTER (WHERE desertor) AS desertores,
                           round(100.0 * count(*) FILTER (WHERE desertor)
                                 / count(*) FILTER (WHERE tiene_matriculas), 2) AS tasa_desercion_pct
                    FROM base_estudiante""")
    r.tabla(tot)

    r("### 1.4 Por cohorte (periodo de ingreso)")
    coh = tasa_por(con, "cohorte", "grupo")
    coh = coh.merge(per[["id_periodo", "es_inferido"]].rename(columns={"id_periodo": "grupo"}), on="grupo", how="left")
    ventana = q(con, """SELECT cohorte AS grupo, round(avg(periodos_matriculados), 2) AS periodos_observados_prom
                        FROM base_estudiante WHERE tiene_matriculas GROUP BY 1""")
    r.tabla(coh.merge(ventana, on="grupo", how="left"))

    r("### 1.5 Por programa")
    r.tabla(tasa_por(con, "programa"))

    r("### 1.6 Contraste: definición por matrícula vs. `estado` administrativo")
    r.tabla(q(con, """SELECT estado, count(*) FILTER (WHERE desertor) AS desertores,
                             count(*) FILTER (WHERE NOT desertor) AS no_desertores
                      FROM base_estudiante WHERE tiene_matriculas GROUP BY 1 ORDER BY 1"""))

    r("### 1.7 Deserción entre periodos consecutivos (retención)")
    r("Estudiantes con matrícula `Activa` en el periodo P que no tienen ninguna matrícula `Activa` en P+1.")
    r.tabla(q(con, """
        WITH act AS (SELECT DISTINCT f.sk_estudiante, p.orden, p.id_periodo
                     FROM fact_matricula f JOIN dim_periodo p USING (sk_periodo) WHERE f.estado = 'Activa'),
             pares AS (SELECT DISTINCT a.orden, a.id_periodo, b.id_periodo AS siguiente
                       FROM act a JOIN act b ON b.orden = (SELECT min(orden) FROM act WHERE orden > a.orden))
        SELECT pa.id_periodo AS periodo, pa.siguiente,
               count(DISTINCT a.sk_estudiante) AS activos_en_periodo,
               count(DISTINCT a.sk_estudiante) FILTER (WHERE b.sk_estudiante IS NULL) AS no_continuan,
               round(100.0 * count(DISTINCT a.sk_estudiante) FILTER (WHERE b.sk_estudiante IS NULL)
                     / count(DISTINCT a.sk_estudiante), 2) AS tasa_no_continuidad_pct
        FROM pares pa JOIN act a ON a.orden = pa.orden
        LEFT JOIN act b ON b.sk_estudiante = a.sk_estudiante AND b.id_periodo = pa.siguiente
        GROUP BY 1, 2 ORDER BY 1"""))
    r("**Limitaciones:** las cohortes 2024-1, 2024-2 y 2025-1 solo se observan desde 2025-2 (censura por la "
      "izquierda): quien desertó antes de 2025-2 no aparece. No hay datos de grado, por lo que un graduado se "
      "contaría como desertor (en pregrado de 6+ semestres ninguna cohorte observada debería haber egresado aún).")
    r()


# ---------------------------------------------------------------------------
# 2. Pregunta 5a
# ---------------------------------------------------------------------------
SQL_REPROBACION = """
SELECT a.id_asignatura, a.nombre AS asignatura, pr.nombre AS programa,
       count(*) FILTER (WHERE c.tiene_nota)                    AS calificados,
       count(*) FILTER (WHERE c.aprobada = FALSE)              AS reprobados,
       round(100.0 * count(*) FILTER (WHERE c.aprobada = FALSE)
             / nullif(count(*) FILTER (WHERE c.tiene_nota), 0), 2) AS tasa_reprobacion_pct,
       round(avg(c.nota_final), 2)                             AS promedio_nota,
       count(DISTINCT p.id_periodo)                            AS periodos
FROM fact_calificacion c
JOIN fact_matricula f USING (id_matricula)
JOIN dim_asignatura a ON a.sk_asignatura = f.sk_asignatura
JOIN dim_programa pr ON pr.sk_programa = a.sk_programa
JOIN dim_periodo p ON p.sk_periodo = f.sk_periodo
GROUP BY 1, 2, 3
"""


def seccion_reprobacion(con, r: Reporte) -> None:
    r("## 2. Pregunta 5a: ¿qué asignaturas concentran mayor reprobación y en qué periodos?")
    r("- **Tasa de reprobación** = calificaciones con `aprobada = FALSE` / calificaciones con nota × 100. "
      "`aprobada` se recalculó en Plata como `nota_final >= 3.0`. Las notas faltantes no entran al denominador.")
    inst = q(con, """SELECT count(*) FILTER (WHERE tiene_nota) AS calificados,
                            count(*) FILTER (WHERE aprobada = FALSE) AS reprobados,
                            round(100.0 * count(*) FILTER (WHERE aprobada = FALSE)
                                  / count(*) FILTER (WHERE tiene_nota), 2) AS tasa_reprobacion_pct
                     FROM fact_calificacion""")
    tasa_inst = float(inst["tasa_reprobacion_pct"].iloc[0])
    r(f"- Referencia institucional: **{tasa_inst:.2f} %** "
      f"({int(inst['reprobados'].iloc[0]):,} de {int(inst['calificados'].iloc[0]):,} calificaciones).")
    r()
    base = q(con, SQL_REPROBACION)
    base["z_vs_institucional"] = _z(base["tasa_reprobacion_pct"], base["calificados"], tasa_inst)
    base["significativo_95"] = base["z_vs_institucional"] >= 1.96
    r("- `z_vs_institucional` = (tasa − tasa institucional) / error estándar binomial. Con ~350 calificados "
      "por asignatura, solo |z| ≥ 1.96 indica una diferencia que no se explica por azar al 95 %.")
    r(f"- Asignaturas con reprobación significativamente mayor a la institucional: "
      f"**{int(base['significativo_95'].sum())} de {len(base)}**. Rango de tasas por asignatura: "
      f"{base['tasa_reprobacion_pct'].min():.2f} % a {base['tasa_reprobacion_pct'].max():.2f} %.")
    r()
    r(f"### 2.1 Top 10 por tasa de reprobación (asignaturas con ≥ {MIN_CALIFICADOS} calificados)")
    r.tabla(base[base["calificados"] >= MIN_CALIFICADOS]
            .sort_values(["tasa_reprobacion_pct", "reprobados"], ascending=False).head(10))
    r("### 2.2 Top 10 por volumen absoluto de reprobados")
    top_vol = base.sort_values(["reprobados", "tasa_reprobacion_pct"], ascending=False).head(10)
    r.tabla(top_vol)

    r("### 2.3 Desglose por periodo (asignaturas de ambos top 10)")
    ids = sorted(set(top_vol["id_asignatura"]) |
                 set(base[base["calificados"] >= MIN_CALIFICADOS]
                     .sort_values(["tasa_reprobacion_pct", "reprobados"], ascending=False).head(10)["id_asignatura"]))
    det = q(con, f"""
        SELECT a.id_asignatura, p.id_periodo,
               count(*) FILTER (WHERE c.tiene_nota) AS calificados,
               count(*) FILTER (WHERE c.aprobada = FALSE) AS reprobados,
               round(100.0 * count(*) FILTER (WHERE c.aprobada = FALSE)
                     / nullif(count(*) FILTER (WHERE c.tiene_nota), 0), 2) AS tasa
        FROM fact_calificacion c JOIN fact_matricula f USING (id_matricula)
        JOIN dim_asignatura a ON a.sk_asignatura = f.sk_asignatura
        JOIN dim_periodo p ON p.sk_periodo = f.sk_periodo
        WHERE a.id_asignatura IN ({','.join('?' * len(ids))})
        GROUP BY 1, 2""", ids)
    piv = det.pivot(index="id_asignatura", columns="id_periodo", values="tasa")
    vol = det.pivot(index="id_asignatura", columns="id_periodo", values="calificados")
    periodos = list(piv.columns)
    zper = _z(piv, vol, tasa_inst)
    sobre = (piv > tasa_inst).sum(axis=1)
    sig = (zper >= 1.96)
    con_datos = piv.notna().sum(axis=1)
    z_total = base.set_index("id_asignatura")["z_vs_institucional"]

    def patron(a: str) -> str:
        picos = [p for p in periodos if bool(sig.loc[a, p])]
        if len(picos) >= 2 or (sobre[a] == con_datos[a] and z_total[a] >= 1.96):
            return "Persistente"
        if len(picos) == 1:
            return f"Puntual (pico en {picos[0]})"
        return "Dentro de la variación aleatoria"

    piv.columns = [f"tasa_{c}_pct" for c in piv.columns]
    vol.columns = [f"n_{c}" for c in vol.columns]
    out = piv.join(vol).reset_index()
    out["periodos_sobre_media"] = (sobre.astype(str) + "/" + con_datos.astype(str)).values
    out["periodos_significativos"] = sig.sum(axis=1).values
    out["z_total"] = out["id_asignatura"].map(z_total)
    out["patron"] = out["id_asignatura"].map(patron)
    r(f"Tasa por periodo (%), calificados por periodo (n), periodos sobre la media institucional "
      f"({tasa_inst:.2f} %) y periodos con exceso estadísticamente significativo (z ≥ 1.96). Periodos: "
      f"{', '.join(periodos)}. Con ~120 calificados por periodo, el error estándar es ≈ 4.4 puntos, así que "
      f"diferencias por periodo menores a ~8.6 puntos no son concluyentes.")
    r("Regla de patrón: **Persistente** = exceso significativo en 2+ periodos, o sobre la media en todos con "
      "z total ≥ 1.96; **Puntual** = un solo periodo significativo; resto = dentro de la variación aleatoria.")
    r()
    r.tabla(out.sort_values("z_total", ascending=False))

    r("### 2.4 Reprobación por periodo y programa")
    r.tabla(q(con, """
        SELECT pr.nombre AS programa, p.id_periodo,
               count(*) FILTER (WHERE c.tiene_nota) AS calificados,
               round(100.0 * count(*) FILTER (WHERE c.aprobada = FALSE)
                     / nullif(count(*) FILTER (WHERE c.tiene_nota), 0), 2) AS tasa_reprobacion_pct
        FROM fact_calificacion c JOIN fact_matricula f USING (id_matricula)
        JOIN dim_programa pr ON pr.sk_programa = f.sk_programa
        JOIN dim_periodo p ON p.sk_periodo = f.sk_periodo
        GROUP BY 1, 2 ORDER BY 1, 2""").pivot(index="programa", columns="id_periodo",
                                              values="tasa_reprobacion_pct").reset_index())


# ---------------------------------------------------------------------------
# 3. Pregunta 5b
# ---------------------------------------------------------------------------
VARIABLES_NUMERICAS = [
    ("promedio_nota", "Promedio nota_final (todo el historial)"),
    ("inasistencias_prom", "Inasistencias promedio por asignatura (historial)"),
    ("pct_reprobadas", "% asignaturas reprobadas (historial)"),
    ("pct_retiro_cancelacion", "% matrículas retiradas/canceladas (historial)"),
    ("promedio_nota_p1", "Promedio nota_final (primer periodo observado)"),
    ("inasistencias_prom_p1", "Inasistencias promedio (primer periodo observado)"),
    ("pct_reprobadas_p1", "% reprobadas (primer periodo observado)"),
    ("pct_retiro_cancelacion_p1", "% retiradas/canceladas (primer periodo observado)"),
    ("estrato", "Estrato"),
]


def _cohen_d(a: pd.Series, b: pd.Series) -> float:
    a, b = a.dropna().astype(float), b.dropna().astype(float)
    if len(a) < 2 or len(b) < 2:
        return float("nan")
    sp = (((len(a) - 1) * a.var() + (len(b) - 1) * b.var()) / (len(a) + len(b) - 2)) ** 0.5
    return (a.mean() - b.mean()) / sp if sp else float("nan")


def seccion_riesgo(con, r: Reporte) -> None:
    r("## 3. Pregunta 5b: ¿qué perfiles tienen mayor riesgo de deserción y qué variables lo anticipan?")
    r("Población: estudiantes con matrícula. Se compara la tasa de deserción (definición de la sección 1) y la "
      "distribución del `estado` administrativo. Las asociaciones son **correlacionales**, no causales. "
      "`z_vs_institucional` compara cada grupo con la tasa institucional: |z| ≥ 1.96 es significativo al 95 %.")
    r()
    for dim, titulo in [("estrato", "Estrato"), ("programa", "Programa"), ("modalidad", "Modalidad"),
                        ("cohorte", "Cohorte"), ("rango_edad", "Rango de edad")]:
        r(f"### 3.{['estrato','programa','modalidad','cohorte','rango_edad'].index(dim) + 1} Por {titulo.lower()}")
        t = tasa_por(con, dim, "grupo")
        r.tabla(t)
        if t["grupo"].nunique() == 1:
            r(f"_Solo existe un valor de {dim} en los datos ({t['grupo'].iloc[0]}): esta variable no puede "
              f"discriminar el riesgo._")
            r()

    df = q(con, "SELECT * FROM base_estudiante WHERE tiene_matriculas")
    r("### 3.6 Variables académicas por quintil (tasa de deserción)")
    r("Quintiles calculados sobre todos los estudiantes con dato (Q1 = valores más bajos).")
    for col, nombre in VARIABLES_NUMERICAS[:8]:
        s = df[[col, "desertor"]].dropna()
        try:
            s["quintil"] = pd.qcut(s[col], 5, labels=[f"Q{i}" for i in range(1, 6)], duplicates="drop")
        except ValueError:
            continue
        g = s.groupby("quintil", observed=True).agg(rango_min=(col, "min"), rango_max=(col, "max"),
                                                    estudiantes=("desertor", "size"),
                                                    desertores=("desertor", "sum")).reset_index()
        g["tasa_desercion_pct"] = (100 * g["desertores"] / g["estudiantes"]).round(2)
        g["desertores"] = g["desertores"].astype(int)
        r(f"**{nombre}**")
        r.tabla(g)

    r("### 3.7 Desertores vs. no desertores: ¿qué variable separa más?")
    r("Diferencia estandarizada (d de Cohen = diferencia de medias / desviación combinada). |d| ≥ 0.8 es un "
      "efecto grande, 0.5 mediano, 0.2 pequeño. Se ordena por |d|.")
    filas = []
    for col, nombre in VARIABLES_NUMERICAS:
        d_ = df[df["desertor"]][col].astype(float)
        a_ = df[~df["desertor"].astype(bool)][col].astype(float)
        filas.append({"variable": nombre, "media_desertores": d_.mean(), "media_no_desertores": a_.mean(),
                      "diferencia": d_.mean() - a_.mean(), "d_cohen": _cohen_d(d_, a_),
                      "n_desertores": int(d_.notna().sum()), "n_no_desertores": int(a_.notna().sum())})
    comp = pd.DataFrame(filas)
    comp["abs_d"] = comp["d_cohen"].abs()
    comp = comp.sort_values("abs_d", ascending=False).drop(columns="abs_d")
    for c in ("media_desertores", "media_no_desertores", "diferencia", "d_cohen"):
        comp[c] = comp[c].round(3)
    r.tabla(comp)
    r("Variables categóricas: brecha entre la categoría con mayor y menor tasa de deserción (grupos con ≥ 30 "
      "estudiantes).")
    filas_cat = []
    for dim in ["estrato", "programa", "modalidad", "cohorte", "rango_edad"]:
        t = tasa_por(con, dim)
        t = t[t["estudiantes"] >= 30]
        if len(t) < 2:
            filas_cat.append({"variable": dim, "categorias": len(t), "tasa_max_pct": None, "tasa_min_pct": None,
                              "brecha_pp": None, "grupo_mayor_riesgo": "N/A (una sola categoría)"})
            continue
        mx, mn = t.loc[t["tasa_desercion_pct"].idxmax()], t.loc[t["tasa_desercion_pct"].idxmin()]
        filas_cat.append({"variable": dim, "categorias": len(t), "tasa_max_pct": mx["tasa_desercion_pct"],
                          "tasa_min_pct": mn["tasa_desercion_pct"],
                          "brecha_pp": round(mx["tasa_desercion_pct"] - mn["tasa_desercion_pct"], 2),
                          "grupo_mayor_riesgo": str(mx["grupo"])})
    r.tabla(pd.DataFrame(filas_cat).sort_values("brecha_pp", ascending=False, na_position="last"))
    r("Lectura: la brecha por cohorte refleja sobre todo el tiempo de exposición (la cohorte 2026-1 se observa "
      "~1.8 periodos frente a ~2.5 de las demás), no necesariamente un menor riesgo. Las variables del primer "
      "periodo observado se miden antes de que el estudiante deje de matricularse, por lo que son las que "
      "pueden anticipar la deserción.")
    r()

    r("### 3.8 Por estado administrativo (Activo vs. Inactivo vs. Pérdida de calidad)")
    r.tabla(q(con, """
        SELECT estado, count(*) AS estudiantes,
               round(avg(promedio_nota), 3) AS promedio_nota,
               round(avg(inasistencias_prom), 2) AS inasistencias_prom,
               round(100 * avg(pct_reprobadas), 2) AS pct_reprobadas,
               round(100 * avg(pct_retiro_cancelacion), 2) AS pct_retiro_cancelacion,
               round(avg(promedio_nota_p1), 3) AS promedio_nota_p1,
               round(avg(inasistencias_prom_p1), 2) AS inasistencias_p1,
               round(avg(estrato), 2) AS estrato_prom
        FROM base_estudiante WHERE tiene_matriculas GROUP BY 1 ORDER BY 1"""))


# ---------------------------------------------------------------------------
# 4. Calidad
# ---------------------------------------------------------------------------
def seccion_calidad(con, r: Reporte, silver_dir: Path) -> None:
    r("## 4. Revisión rápida de calidad")
    r("### 4.1 Cuarentena por tabla y motivo (tabla `calidad_resumen` en DuckDB)")
    cr = q(con, """SELECT tabla, regla AS motivo_rechazo, filas_afectadas AS filas
                   FROM calidad_resumen WHERE accion = 'CUARENTENA' AND filas_afectadas > 0
                   ORDER BY tabla, filas DESC""")
    total = int(cr["filas"].sum())
    r.tabla(pd.concat([cr, pd.DataFrame([{"tabla": "TOTAL", "motivo_rechazo": "", "filas": total}])],
                      ignore_index=True))
    archivos = sorted(silver_dir.glob("cuarentena_*.parquet"))
    if archivos:
        patron = str(silver_dir / "cuarentena_*.parquet").replace("\\", "/")
        fis = q(con, f"SELECT tabla, motivo AS motivo_rechazo, count(*) AS filas FROM read_parquet('{patron}', union_by_name=true) "
                     f"GROUP BY 1, 2 ORDER BY 1, 3 DESC")
        coincide = fis.sort_values(["tabla", "motivo_rechazo"]).reset_index(drop=True) \
            .equals(cr.sort_values(["tabla", "motivo_rechazo"]).reset_index(drop=True))
        r(f"Verificación contra los archivos físicos `silver/cuarentena_*.parquet`: {int(fis['filas'].sum()):,} "
          f"registros; desglose {'**idéntico**' if coincide else '**DIFERENTE (revisar)**'} al de `calidad_resumen`.")
        r()

    r("### 4.2 Notas vacías por estado de la matrícula")
    r.tabla(q(con, """
        SELECT c.estado_nota, f.estado AS estado_matricula, p.id_periodo, p.esta_cerrado, count(*) AS filas
        FROM fact_calificacion c JOIN fact_matricula f USING (id_matricula)
        JOIN dim_periodo p ON p.sk_periodo = f.sk_periodo
        WHERE c.nota_final IS NULL GROUP BY ALL ORDER BY 1, 2, 3"""))
    r.tabla(q(con, """
        SELECT 'NOTA_FALTANTE_REVISAR' AS marca,
               count(*) FILTER (WHERE f.estado = 'Activa') AS activa,
               count(*) FILTER (WHERE f.estado = 'Retirada') AS retirada,
               count(*) FILTER (WHERE f.estado = 'Cancelada') AS cancelada,
               count(*) AS total
        FROM fact_calificacion c JOIN fact_matricula f USING (id_matricula)
        WHERE c.estado_nota = 'NOTA_FALTANTE_REVISAR'"""))
    r.tabla(q(con, """
        SELECT f.estado AS estado_matricula, count(*) AS matriculas,
               count(c.id_matricula) AS con_registro_calificacion
        FROM fact_matricula f LEFT JOIN fact_calificacion c USING (id_matricula) GROUP BY 1 ORDER BY 1"""))


def main(argv: Optional[List[str]] = None) -> int:
    p = argparse.ArgumentParser(description="Análisis de negocio sobre la capa Oro (solo lectura).")
    p.add_argument("--db", type=Path, default=PROJECT_ROOT / "data_lake" / "gold" / "universidad.duckdb")
    p.add_argument("--output", type=Path, default=PROJECT_ROOT / "docs" / "resultados_analisis_negocio.md")
    args = p.parse_args(argv)
    if not args.db.exists():
        print(f"No existe {args.db}. Ejecuta primero: python -m src.run_pipeline --mode full", file=sys.stderr)
        return 1
    con = duckdb.connect(str(args.db), read_only=True)
    r = Reporte()
    r("# Análisis de negocio: evidencia desde la capa Oro")
    r(f"- Fuente: `{args.db.name}` (solo lectura) | generado {datetime.now():%Y-%m-%d %H:%M}")
    r()
    try:
        seccion_desercion(con, r)
        seccion_reprobacion(con, r)
        seccion_riesgo(con, r)
        seccion_calidad(con, r, args.db.parent.parent / "silver")
    finally:
        con.close()
    texto = r.texto()
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(texto, encoding="utf-8")
    if hasattr(sys.stdout, "reconfigure"):
        try:
            sys.stdout.reconfigure(encoding="utf-8")
        except (ValueError, OSError):
            pass
    print(texto)
    print(f"Reporte guardado en {args.output}")
    return 0


if __name__ == "__main__":
    sys.exit(main())

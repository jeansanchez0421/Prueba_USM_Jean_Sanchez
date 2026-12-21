"""Capa Oro: modelo dimensional (estrella) listo para Power BI.

Tablas:
  dim_programa, dim_periodo (incluye periodos inferidos con es_inferido=True), dim_asignatura,
  dim_docente (nombre enmascarado, sin correo), dim_estudiante (seudonimizada, sin PII en claro),
  fact_matricula (grano: una matrícula), fact_calificacion (grano: una calificación por matrícula).

Convenciones:
  - Claves sustitutas sk_* enteras, deterministas (orden de la clave natural) => reconstrucción idempotente.
  - Miembro desconocido sk = -1 en cada dimensión para FK faltantes (nunca se pierden hechos).
  - Salidas: data_lake/gold/{tabla}.parquet, {tabla}.csv (UTF-8 con BOM para Excel/Power BI)
    y data_lake/gold/universidad.duckdb (se recrea completa en cada ejecución).
"""
from __future__ import annotations

import logging
from typing import Dict

import duckdb
import pandas as pd

from src.config import Settings
from src.security import enmascarar_docentes, seudonimizar_estudiantes

LOG = logging.getLogger("gold")

DESCONOCIDO = -1


def _leer(settings: Settings, nombre: str) -> pd.DataFrame:
    return pd.read_parquet(settings.silver_dir / f"{nombre}.parquet")


def _con_sk(df: pd.DataFrame, clave: str, sk: str) -> pd.DataFrame:
    df = df.sort_values(clave, kind="mergesort").reset_index(drop=True)
    df.insert(0, sk, range(1, len(df) + 1))
    return df


def _agregar_desconocido(df: pd.DataFrame, sk: str, valores: Dict) -> pd.DataFrame:
    fila = {c: None for c in df.columns}
    fila.update({sk: DESCONOCIDO, **valores})
    out = pd.concat([pd.DataFrame([fila]), df], ignore_index=True)
    # Conservar tipos: enteros como Int64 nullable (evita '2.0' en CSV) y booleanos como boolean
    for c, tipo in df.dtypes.items():
        if pd.api.types.is_integer_dtype(tipo):
            out[c] = pd.to_numeric(out[c]).astype("Int64")
        elif pd.api.types.is_bool_dtype(tipo) or str(tipo) == "boolean":
            out[c] = out[c].astype("boolean")
    out[sk] = out[sk].astype("int64")
    return out


def _mapear(serie: pd.Series, dim: pd.DataFrame, clave: str, sk: str) -> pd.Series:
    return serie.map(dim.dropna(subset=[clave]).set_index(clave)[sk]).fillna(DESCONOCIDO).astype("int64")


def _bandera_desercion(mat: pd.DataFrame) -> pd.DataFrame:
    """Deserción (definición del proyecto): el estudiante tuvo matrícula en la ventana observada y no tiene
    ninguna matrícula 'Activa' en el último periodo con matrículas registradas."""
    orden = sorted(mat["periodo"].dropna().unique())
    ultimo = orden[-1]
    g = mat.groupby("id_estudiante")
    activos_ultimo = set(mat.loc[(mat["periodo"] == ultimo) & (mat["estado"] == "Activa"), "id_estudiante"])
    out = pd.DataFrame({"id_estudiante": list(g.groups.keys())})
    out["periodos_matriculados"] = out["id_estudiante"].map(g["periodo"].nunique())
    out["es_desertor"] = ~out["id_estudiante"].isin(activos_ultimo)
    return out


def construir_dimensiones(settings: Settings) -> Dict[str, pd.DataFrame]:
    salt = settings.pii_salt
    ref = settings.fecha_referencia
    programas, periodos = _leer(settings, "programas"), _leer(settings, "periodos")
    asignaturas, docentes = _leer(settings, "asignaturas"), _leer(settings, "docentes")
    estudiantes = _leer(settings, "estudiantes")

    dim_programa = _con_sk(programas.drop(columns=["_run_id", "_ingested_at"], errors="ignore"),
                           "id_programa", "sk_programa")
    dim_programa = _agregar_desconocido(dim_programa, "sk_programa",
                                        {"id_programa": "N/D", "nombre": "Sin programa", "nivel": "N/D",
                                         "modalidad": "N/D"})

    # dim_periodo: catálogo oficial + periodos inferidos (cohortes de ingreso fuera del catálogo)
    oficiales = periodos[["id_periodo", "fecha_inicio", "fecha_fin", "esta_cerrado"]].assign(es_inferido=False)
    inferidos_ids = sorted(set(estudiantes["periodo_ingreso"].dropna()) - set(oficiales["id_periodo"]))
    inferidos = pd.DataFrame({"id_periodo": inferidos_ids, "fecha_inicio": None, "fecha_fin": None,
                              "esta_cerrado": True, "es_inferido": True})
    dim_periodo = pd.concat([oficiales, inferidos], ignore_index=True)
    dim_periodo["anio"] = dim_periodo["id_periodo"].str[:4].astype(int)
    dim_periodo["semestre"] = dim_periodo["id_periodo"].str[-1].astype(int)
    dim_periodo["etiqueta"] = dim_periodo["anio"].astype(str) + " - S" + dim_periodo["semestre"].astype(str)
    dim_periodo = _con_sk(dim_periodo, "id_periodo", "sk_periodo")
    dim_periodo["orden"] = dim_periodo["sk_periodo"]
    dim_periodo = _agregar_desconocido(dim_periodo, "sk_periodo", {"id_periodo": "N/D", "etiqueta": "Sin periodo",
                                                                   "es_inferido": False})

    dim_asignatura = _con_sk(asignaturas[["id_asignatura", "id_programa", "nombre", "creditos", "semestre"]],
                             "id_asignatura", "sk_asignatura")
    dim_asignatura["sk_programa"] = _mapear(dim_asignatura["id_programa"], dim_programa, "id_programa", "sk_programa")
    dim_asignatura = _agregar_desconocido(dim_asignatura, "sk_asignatura",
                                          {"id_asignatura": "N/D", "nombre": "Sin asignatura",
                                           "sk_programa": DESCONOCIDO})

    dim_docente = _con_sk(enmascarar_docentes(docentes[["id_docente", "nombre", "correo", "vinculacion"]]),
                          "id_docente", "sk_docente")
    dim_docente = _agregar_desconocido(dim_docente, "sk_docente", {"id_docente": "N/D", "vinculacion": "N/D"})

    est = seudonimizar_estudiantes(estudiantes, salt, ref)
    est = est.merge(_bandera_desercion(_leer(settings, "matriculas")), on="id_estudiante", how="left")
    est["tiene_matriculas"] = est["periodos_matriculados"].notna()
    est["es_desertor"] = est["es_desertor"].fillna(False).astype(bool)
    est["periodos_matriculados"] = est["periodos_matriculados"].astype("Int64")
    est["sk_programa"] = _mapear(est["id_programa"], dim_programa, "id_programa", "sk_programa")
    est["sk_periodo_ingreso"] = _mapear(est["periodo_ingreso"], dim_periodo, "id_periodo", "sk_periodo")
    est = _con_sk(est, "id_estudiante", "sk_estudiante")
    # Tabla puente privada (solo Plata/zona restringida) para mapear id_estudiante -> sk
    puente = est[["sk_estudiante", "id_estudiante"]].copy()
    dim_estudiante = est[["sk_estudiante", "estudiante_key", "documento_hash", "tipo_documento", "nombres_mask",
                          "apellidos_mask", "correo_mask", "telefono_mask", "anio_nacimiento", "rango_edad",
                          "estrato", "sk_programa", "programa_inferido", "sk_periodo_ingreso", "periodo_ingreso",
                          "periodo_ingreso_en_catalogo", "estado", "tiene_matriculas", "periodos_matriculados",
                          "es_desertor"]].rename(columns={"periodo_ingreso": "cohorte"})
    dim_estudiante = _agregar_desconocido(dim_estudiante, "sk_estudiante",
                                          {"sk_programa": DESCONOCIDO, "sk_periodo_ingreso": DESCONOCIDO,
                                           "rango_edad": "Desconocido", "estado": "N/D",
                                           "tiene_matriculas": False, "es_desertor": False})
    return {"dim_programa": dim_programa, "dim_periodo": dim_periodo, "dim_asignatura": dim_asignatura,
            "dim_docente": dim_docente, "dim_estudiante": dim_estudiante, "_puente_estudiante": puente}


def construir_hechos(settings: Settings, dims: Dict[str, pd.DataFrame]) -> Dict[str, pd.DataFrame]:
    mat = _leer(settings, "matriculas")
    cal = _leer(settings, "calificaciones")
    puente = dims["_puente_estudiante"]

    f = mat.copy()
    f["sk_estudiante"] = _mapear(f["id_estudiante"], puente, "id_estudiante", "sk_estudiante")
    f["sk_asignatura"] = _mapear(f["id_asignatura"], dims["dim_asignatura"], "id_asignatura", "sk_asignatura")
    f["sk_programa"] = f["sk_asignatura"].map(dims["dim_asignatura"].set_index("sk_asignatura")["sk_programa"]) \
        .fillna(DESCONOCIDO).astype("int64")
    f["sk_docente"] = _mapear(f["id_docente"], dims["dim_docente"], "id_docente", "sk_docente")
    f["sk_periodo"] = _mapear(f["periodo"], dims["dim_periodo"], "id_periodo", "sk_periodo")
    f["es_activa"] = f["estado"].eq("Activa")
    f["es_retiro_o_cancelacion"] = f["estado"].isin(["Retirada", "Cancelada"])
    creditos = dims["dim_asignatura"].set_index("sk_asignatura")["creditos"]
    f["creditos"] = f["sk_asignatura"].map(creditos).astype("Int64")
    fact_matricula = f[["id_matricula", "sk_estudiante", "sk_asignatura", "sk_programa", "sk_docente", "sk_periodo",
                        "estado", "es_activa", "es_retiro_o_cancelacion", "creditos", "fecha_matricula",
                        "fecha_matricula_valida"]].sort_values("id_matricula").reset_index(drop=True)

    c = cal.merge(fact_matricula[["id_matricula", "sk_estudiante", "sk_asignatura", "sk_programa", "sk_docente",
                                  "sk_periodo", "creditos"]], on="id_matricula", how="inner")
    c["tiene_nota"] = c["nota_final"].notna()
    c["puntos_ponderados"] = c["nota_final"] * c["creditos"]
    fact_calificacion = c[["id_matricula", "sk_estudiante", "sk_asignatura", "sk_programa", "sk_docente",
                           "sk_periodo", "corte1", "corte2", "corte3", "nota_final", "inasistencias", "aprobada",
                           "tiene_nota", "estado_nota", "creditos", "puntos_ponderados"]] \
        .sort_values("id_matricula").reset_index(drop=True)
    return {"fact_matricula": fact_matricula, "fact_calificacion": fact_calificacion}


VISTAS_SQL = {
    "vw_matricula_programa_periodo": """
        SELECT p.nombre AS programa, pe.id_periodo, pe.etiqueta,
               COUNT(*) AS matriculas,
               COUNT(DISTINCT f.sk_estudiante) AS estudiantes,
               SUM(CASE WHEN f.es_retiro_o_cancelacion THEN 1 ELSE 0 END) AS retiros_cancelaciones
        FROM fact_matricula f
        JOIN dim_programa p ON p.sk_programa = f.sk_programa
        JOIN dim_periodo pe ON pe.sk_periodo = f.sk_periodo
        GROUP BY 1, 2, 3""",
    "vw_rendimiento_asignatura": """
        SELECT a.id_asignatura, a.nombre AS asignatura, p.nombre AS programa, pe.id_periodo,
               COUNT(*) FILTER (WHERE c.tiene_nota) AS calificados,
               ROUND(AVG(c.nota_final), 2) AS promedio,
               ROUND(AVG(CASE WHEN c.aprobada THEN 1.0 WHEN c.aprobada = FALSE THEN 0.0 END), 4) AS tasa_aprobacion,
               COUNT(*) FILTER (WHERE c.aprobada = FALSE) AS reprobados
        FROM fact_calificacion c
        JOIN dim_asignatura a ON a.sk_asignatura = c.sk_asignatura
        JOIN dim_programa p ON p.sk_programa = c.sk_programa
        JOIN dim_periodo pe ON pe.sk_periodo = c.sk_periodo
        GROUP BY 1, 2, 3, 4""",
}


def escribir_gold(settings: Settings, tablas: Dict[str, pd.DataFrame]) -> Dict[str, int]:
    out = settings.gold_dir
    out.mkdir(parents=True, exist_ok=True)
    db_path = out / "universidad.duckdb"
    tmp_db = out / "universidad.duckdb.tmp"
    if tmp_db.exists():
        tmp_db.unlink()
    con = duckdb.connect(str(tmp_db))
    conteos = {}
    try:
        for nombre, df in tablas.items():
            df.to_parquet(out / f"{nombre}.parquet", index=False)
            df.to_csv(out / f"{nombre}.csv", index=False, encoding="utf-8-sig")
            con.register("_df", df)
            con.execute(f"CREATE TABLE {nombre} AS SELECT * FROM _df")
            con.unregister("_df")
            conteos[nombre] = len(df)
            LOG.info("Tabla oro escrita", extra={"tabla": nombre, "filas": len(df)})
        resumen = settings.silver_dir / "calidad_resumen.csv"
        if resumen.exists():
            cr = pd.read_csv(resumen)
            cr.to_csv(out / "calidad_resumen.csv", index=False, encoding="utf-8-sig")
            cr.to_parquet(out / "calidad_resumen.parquet", index=False)
            con.execute("CREATE TABLE calidad_resumen AS SELECT * FROM read_csv_auto(?, header=true)", [str(resumen)])
        for vista, sql in VISTAS_SQL.items():
            con.execute(f"CREATE VIEW {vista} AS {sql}")
    finally:
        con.close()
    # Reemplazo atómico: la base anterior solo se sustituye si la nueva se construyó completa
    tmp_db.replace(db_path)
    return conteos


def construir_gold(settings: Settings) -> Dict[str, int]:
    dims = construir_dimensiones(settings)
    hechos = construir_hechos(settings, dims)
    tablas = {k: v for k, v in {**dims, **hechos}.items() if not k.startswith("_")}
    return escribir_gold(settings, tablas)

"""Prototipo de alerta temprana de deserción (interpretable, solo con variables tempranas).

Modelo: regresión logística (IRLS con regularización L2 leve), implementada con NumPy para no añadir
dependencias y para que cada coeficiente sea explicable. Variables del PRIMER periodo observado de cada
estudiante (antecedentes de la deserción):
  - Modelo A "mitad de periodo": promedio de corte1 + inasistencias promedio.
  - Modelo B "fin del primer periodo": promedio nota_final + inasistencias promedio + % reprobadas.
  - Línea base: solo inasistencias.

Validación:
  1. Split estratificado 70/30 (semilla fija) a nivel estudiante. Etiqueta = dim_estudiante.es_desertor.
  2. Validación fuera de tiempo: entrenar con 2025-2 -> ¿continúa en 2026-1? y probar con 2026-1 -> ¿continúa
     en 2026-2? (mismas variables, medidas en el periodo P).

Salidas:
  - data_lake/gold/alerta_temprana_estudiantes.csv (+ .parquet): sk_estudiante, id_estudiante_hash,
    puntaje (0-100), nivel_riesgo (Alto/Medio/Bajo), modelo, conjunto, variables usadas y etiqueta observada.
  - docs/resultados_alerta_temprana.md: métricas, coeficientes y límites.

Uso:
    python -m src.alerta_temprana
"""
from __future__ import annotations

import argparse
import sys
from datetime import datetime
from pathlib import Path
from typing import Dict, List, Optional, Tuple

import duckdb
import numpy as np
import pandas as pd

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from src.analisis_negocio import Reporte  # noqa: E402
from src.config import PROJECT_ROOT  # noqa: E402

SEMILLA = 42
PCT_TEST = 0.30
CORTE_ALTO = 0.80    # percentil del puntaje en entrenamiento a partir del cual el riesgo es Alto (top 20 %)
CORTE_MEDIO = 0.50   # Medio = entre el percentil 50 y 80; Bajo = por debajo del 50

MODELOS: Dict[str, Tuple[str, List[str]]] = {
    "base_inasistencias": ("Línea base: solo inasistencias", ["inasistencias_p1"]),
    "A_mitad_periodo": ("A. Mitad de periodo: corte1 + inasistencias", ["corte1_p1", "inasistencias_p1"]),
    "B_fin_primer_periodo": ("B. Fin del primer periodo: nota_final + inasistencias + % reprobadas",
                             ["nota_final_p1", "inasistencias_p1", "pct_reprobadas_p1"]),
}

SQL_PRIMER_PERIODO = """
WITH mat AS (
    SELECT f.id_matricula, f.sk_estudiante, f.estado, p.orden, p.id_periodo
    FROM fact_matricula f JOIN dim_periodo p USING (sk_periodo)
),
primero AS (SELECT sk_estudiante, min(orden) AS orden_p1 FROM mat GROUP BY 1)
SELECT e.sk_estudiante, e.estudiante_key AS id_estudiante_hash, e.cohorte, e.es_desertor,
       any_value(m.id_periodo)                                           AS periodo_p1,
       avg(c.corte1)                                                     AS corte1_p1,
       avg(c.nota_final)                                                 AS nota_final_p1,
       avg(c.inasistencias)                                              AS inasistencias_p1,
       avg(CASE WHEN c.aprobada = FALSE THEN 1.0 WHEN c.aprobada THEN 0.0 END) AS pct_reprobadas_p1,
       count(c.id_matricula)                                             AS asignaturas_calificadas_p1
FROM dim_estudiante e
JOIN primero pr USING (sk_estudiante)
JOIN mat m ON m.sk_estudiante = e.sk_estudiante AND m.orden = pr.orden_p1
LEFT JOIN fact_calificacion c ON c.id_matricula = m.id_matricula
WHERE e.sk_estudiante <> -1 AND e.tiene_matriculas
GROUP BY 1, 2, 3, 4
"""

SQL_CONTINUIDAD = """
WITH act AS (
    SELECT f.sk_estudiante, p.id_periodo, p.orden,
           avg(c.corte1) AS corte1_p1, avg(c.nota_final) AS nota_final_p1, avg(c.inasistencias) AS inasistencias_p1,
           avg(CASE WHEN c.aprobada = FALSE THEN 1.0 WHEN c.aprobada THEN 0.0 END) AS pct_reprobadas_p1
    FROM fact_matricula f JOIN dim_periodo p USING (sk_periodo)
    LEFT JOIN fact_calificacion c USING (id_matricula)
    WHERE f.estado = 'Activa'
    GROUP BY 1, 2, 3
)
SELECT a.*, (b.sk_estudiante IS NULL) AS no_continua
FROM act a
LEFT JOIN act b ON b.sk_estudiante = a.sk_estudiante AND b.orden = a.orden + 1
WHERE a.orden < (SELECT max(orden) FROM act)
"""


# ---------------------------------------------------------------------------
# Modelo
# ---------------------------------------------------------------------------
class RegresionLogistica:
    """Regresión logística por IRLS (Newton-Raphson) con L2 leve sobre variables estandarizadas."""

    def __init__(self, l2: float = 1e-3, max_iter: int = 50, tol: float = 1e-8):
        self.l2, self.max_iter, self.tol = l2, max_iter, tol

    def fit(self, X: np.ndarray, y: np.ndarray) -> "RegresionLogistica":
        self.media_, self.desv_ = X.mean(axis=0), X.std(axis=0, ddof=0)
        self.desv_[self.desv_ == 0] = 1.0
        Z = np.column_stack([np.ones(len(X)), (X - self.media_) / self.desv_])
        w = np.zeros(Z.shape[1])
        reg = self.l2 * np.eye(Z.shape[1])
        reg[0, 0] = 0.0  # no se regulariza el intercepto
        for _ in range(self.max_iter):
            p = 1 / (1 + np.exp(-Z @ w))
            W = p * (1 - p)
            H = Z.T @ (Z * W[:, None]) + reg
            g = Z.T @ (y - p) - reg @ w
            paso = np.linalg.solve(H, g)
            w += paso
            if np.max(np.abs(paso)) < self.tol:
                break
        self.coef_ = w
        return self

    def predict_proba(self, X: np.ndarray) -> np.ndarray:
        Z = np.column_stack([np.ones(len(X)), (X - self.media_) / self.desv_])
        return 1 / (1 + np.exp(-Z @ self.coef_))


def auc(y: np.ndarray, s: np.ndarray) -> float:
    """AUC ROC por estadístico de Mann-Whitney (rangos promedio para empates)."""
    rangos = pd.Series(s).rank(method="average").to_numpy()
    n1 = int(y.sum())
    n0 = len(y) - n1
    if n1 == 0 or n0 == 0:
        return float("nan")
    return float((rangos[y == 1].sum() - n1 * (n1 + 1) / 2) / (n1 * n0))


def metricas(y: np.ndarray, alerta: np.ndarray) -> Dict[str, float]:
    tp = int(((alerta == 1) & (y == 1)).sum())
    fp = int(((alerta == 1) & (y == 0)).sum())
    fn = int(((alerta == 0) & (y == 1)).sum())
    tn = int(((alerta == 0) & (y == 0)).sum())
    precision = tp / (tp + fp) if tp + fp else float("nan")
    recall = tp / (tp + fn) if tp + fn else float("nan")
    f1 = 2 * precision * recall / (precision + recall) if precision and recall else float("nan")
    return {"VP": tp, "FP": fp, "FN": fn, "VN": tn, "precision": round(precision, 3), "recall": round(recall, 3),
            "f1": round(f1, 3), "exactitud": round((tp + tn) / len(y), 3), "alertados": tp + fp}


def split_estratificado(y: np.ndarray, pct_test: float, semilla: int) -> np.ndarray:
    rng = np.random.default_rng(semilla)
    es_test = np.zeros(len(y), dtype=bool)
    for clase in (0, 1):
        idx = np.flatnonzero(y == clase)
        rng.shuffle(idx)
        es_test[idx[: int(round(len(idx) * pct_test))]] = True
    return es_test


def preparar(df: pd.DataFrame, variables: List[str]) -> Tuple[pd.DataFrame, np.ndarray]:
    """Imputa faltantes con la mediana (de todo el conjunto: son pocos y se reporta cuántos)."""
    X = df[variables].astype(float).copy()
    for c in variables:
        X[c] = X[c].fillna(X[c].median())
    return X, X.to_numpy()


# ---------------------------------------------------------------------------
# Ejecución
# ---------------------------------------------------------------------------
def ejecutar(db: Path, salida_csv: Path, salida_md: Path) -> int:
    con = duckdb.connect(str(db), read_only=True)
    try:
        base = con.execute(SQL_PRIMER_PERIODO).df()
        cont = con.execute(SQL_CONTINUIDAD).df()
    finally:
        con.close()

    r = Reporte()
    r("# Alerta temprana de deserción: prototipo interpretable")
    r(f"- Fuente: `{db.name}` (solo lectura) | generado {datetime.now():%Y-%m-%d %H:%M}")
    y = base["es_desertor"].astype(int).to_numpy()
    es_test = split_estratificado(y, PCT_TEST, SEMILLA)
    r(f"- Estudiantes: **{len(base):,}**; desertores: **{int(y.sum()):,}** ({100 * y.mean():.2f} %, desbalance "
      f"≈ 1:{(1 - y.mean()) / y.mean():.1f}).")
    r(f"- Split estratificado: entrenamiento {int((~es_test).sum()):,} | prueba {int(es_test.sum()):,} "
      f"(semilla {SEMILLA}). Tasa de deserción en prueba: {100 * y[es_test].mean():.2f} %.")
    faltantes = base[["corte1_p1", "nota_final_p1", "inasistencias_p1", "pct_reprobadas_p1"]].isna().sum()
    r("- Valores faltantes imputados con la mediana: " + ", ".join(f"{k}={v}" for k, v in faltantes.items()) + ".")
    r("- Niveles de riesgo: **Alto** = puntaje ≥ percentil 80 del entrenamiento (≈ 20 % con mayor riesgo); "
      "**Medio** = percentil 50 a 80; **Bajo** = resto.")
    r()

    resultados, ajustes = [], {}
    for clave, (nombre, variables) in MODELOS.items():
        _, X = preparar(base, variables)
        m = RegresionLogistica().fit(X[~es_test], y[~es_test])
        p_tr, p_te = m.predict_proba(X[~es_test]), m.predict_proba(X[es_test])
        c_alto, c_medio = np.quantile(p_tr, CORTE_ALTO), np.quantile(p_tr, CORTE_MEDIO)
        ajustes[clave] = (m, c_alto, c_medio, variables)
        for etiqueta, corte in [("Alto", c_alto), ("Alto + Medio", c_medio)]:
            met = metricas(y[es_test], (p_te >= corte).astype(int))
            resultados.append({"modelo": nombre, "alerta_si": etiqueta, "auc_entrenamiento": round(auc(y[~es_test], p_tr), 3),
                               "auc_prueba": round(auc(y[es_test], p_te), 3), **met})

    r("## 1. Métricas en el conjunto de prueba")
    r("Precisión = de los alertados, cuántos desertaron. Recall = de los desertores, cuántos fueron alertados. "
      f"Referencia de un alertamiento al azar: precisión ≈ {100 * y[es_test].mean():.1f} %, AUC = 0.5.")
    r.tabla(pd.DataFrame(resultados))

    auc_a = next(x["auc_prueba"] for x in resultados if x["modelo"].startswith("A."))
    auc_b = next(x["auc_prueba"] for x in resultados if x["modelo"].startswith("B."))
    elegido = "A_mitad_periodo" if auc_a >= auc_b - 0.02 else "B_fin_primer_periodo"
    r(f"**Modelo exportado:** {MODELOS[elegido][0]}. Regla: se prefiere el modelo A (disponible antes) salvo que el "
      f"B supere su AUC de prueba en más de 0.02 (A = {auc_a}, B = {auc_b}).")
    r()

    r("## 2. Coeficientes (interpretación)")
    r("Coeficientes sobre variables estandarizadas: el odds ratio indica cuánto se multiplica la probabilidad "
      "relativa (odds) de desertar cuando la variable sube una desviación estándar.")
    filas = []
    for clave, (m, _, _, variables) in ajustes.items():
        for i, v in enumerate(variables, start=1):
            filas.append({"modelo": clave, "variable": v, "coef_estandarizado": round(m.coef_[i], 3),
                          "odds_ratio_por_1_DE": round(float(np.exp(m.coef_[i])), 3),
                          "desviacion_estandar": round(float(m.desv_[i - 1]), 3)})
    r.tabla(pd.DataFrame(filas))

    # Validación fuera de tiempo (no continuidad al periodo siguiente)
    r("## 3. Validación fuera de tiempo (no continuidad P → P+1)")
    periodos = sorted(cont["id_periodo"].unique())
    if len(periodos) >= 2:
        tr, te = cont[cont["id_periodo"] == periodos[0]], cont[cont["id_periodo"] == periodos[1]]
        filas = []
        for clave in ("A_mitad_periodo", "B_fin_primer_periodo"):
            variables = MODELOS[clave][1]
            _, Xtr = preparar(tr, variables)
            _, Xte = preparar(te, variables)
            ytr, yte = tr["no_continua"].astype(int).to_numpy(), te["no_continua"].astype(int).to_numpy()
            m = RegresionLogistica().fit(Xtr, ytr)
            ptr, pte = m.predict_proba(Xtr), m.predict_proba(Xte)
            filas.append({"modelo": clave, "entrena": f"{periodos[0]} (n={len(tr):,})",
                          "prueba": f"{periodos[1]} (n={len(te):,})", "tasa_no_continua_prueba_pct":
                          round(100 * yte.mean(), 2), "auc_prueba": round(auc(yte, pte), 3),
                          **metricas(yte, (pte >= np.quantile(ptr, CORTE_ALTO)).astype(int))})
        r("Se entrena con estudiantes activos en el primer periodo y su continuidad al siguiente, y se prueba en el "
          "periodo posterior, simulando el uso real (el modelo solo ve el pasado). Alerta = nivel Alto.")
        r.tabla(pd.DataFrame(filas))

    # Exportación
    m, c_alto, c_medio, variables = ajustes[elegido]
    _, X = preparar(base, variables)
    prob = m.predict_proba(X)
    out = base[["sk_estudiante", "id_estudiante_hash", "cohorte", "periodo_p1", "corte1_p1", "nota_final_p1",
                "inasistencias_p1", "pct_reprobadas_p1", "asignaturas_calificadas_p1", "es_desertor"]].copy()
    out["puntaje"] = (100 * prob).round(2)
    out["nivel_riesgo"] = np.where(prob >= c_alto, "Alto", np.where(prob >= c_medio, "Medio", "Bajo"))
    out["modelo"] = elegido
    out["conjunto"] = np.where(es_test, "prueba", "entrenamiento")
    out = out.rename(columns={"es_desertor": "desercion_observada"}).sort_values("puntaje", ascending=False)
    salida_csv.parent.mkdir(parents=True, exist_ok=True)
    out.to_csv(salida_csv, index=False, encoding="utf-8-sig")
    out.to_parquet(salida_csv.with_suffix(".parquet"), index=False)

    r("## 4. Distribución de niveles de riesgo (todos los estudiantes)")
    dist = out.groupby("nivel_riesgo").agg(estudiantes=("sk_estudiante", "size"),
                                           desertores_observados=("desercion_observada", "sum"),
                                           puntaje_min=("puntaje", "min"), puntaje_max=("puntaje", "max"))
    dist["tasa_desercion_observada_pct"] = (100 * dist["desertores_observados"] / dist["estudiantes"]).round(2)
    dist["desertores_observados"] = dist["desertores_observados"].astype(int)
    r.tabla(dist.reindex(["Alto", "Medio", "Bajo"]).reset_index())
    r(f"Archivo para Power BI: `{salida_csv.relative_to(PROJECT_ROOT) if salida_csv.is_relative_to(PROJECT_ROOT) else salida_csv}` "
      f"({len(out):,} filas). Se relaciona con `dim_estudiante` por `sk_estudiante` (1:1).")
    r()

    r("## 5. Límites del prototipo")
    r("- **Fuga temporal parcial:** `inasistencias` y `nota_final` son acumulados de fin de periodo; solo `corte1` "
      "está disponible a mitad del semestre. Para una alerta real se necesita asistencia por sesión con fecha.")
    r("- **Etiqueta derivada del estado administrativo:** en estos datos la deserción coincide 100 % con "
      "`estado`; si el sistema real registra el estado con retraso, la etiqueta tendrá ruido.")
    r("- **Desbalance:** ~29 % desertores. Por eso se reportan precisión y recall en dos puntos de corte, no solo "
      "exactitud (alertar a nadie daría ~71 % de exactitud).")
    r("- **Censura y exposición:** la cohorte 2026-1 se observa menos periodos; su etiqueta 'no desertor' es "
      "menos definitiva. Cohortes 2024-1 a 2025-1 se observan desde 2025-2 (no desde su ingreso).")
    r("- **Variables ausentes:** financiación/beca, pagos, trabajo, distancia, uso de plataformas, puntaje de "
      "admisión, tutorías. Estrato, programa y edad no mostraron poder discriminante en el análisis 5b.")
    r("- **Uso responsable:** el puntaje prioriza acompañamiento; no debe usarse para decisiones sancionatorias. "
      "Revisar sesgo por grupo antes de operar y re-entrenar cada periodo.")
    r()

    texto = r.texto()
    salida_md.parent.mkdir(parents=True, exist_ok=True)
    salida_md.write_text(texto, encoding="utf-8")
    if hasattr(sys.stdout, "reconfigure"):
        try:
            sys.stdout.reconfigure(encoding="utf-8")
        except (ValueError, OSError):
            pass
    print(texto)
    print(f"CSV: {salida_csv}\nReporte: {salida_md}")
    return 0


def main(argv: Optional[List[str]] = None) -> int:
    p = argparse.ArgumentParser(description="Prototipo de alerta temprana de deserción.")
    gold = PROJECT_ROOT / "data_lake" / "gold"
    p.add_argument("--db", type=Path, default=gold / "universidad.duckdb")
    p.add_argument("--output-csv", type=Path, default=gold / "alerta_temprana_estudiantes.csv")
    p.add_argument("--output-md", type=Path, default=PROJECT_ROOT / "docs" / "resultados_alerta_temprana.md")
    args = p.parse_args(argv)
    if not args.db.exists():
        print(f"No existe {args.db}. Ejecuta primero: python -m src.run_pipeline --mode full", file=sys.stderr)
        return 1
    return ejecutar(args.db, args.output_csv, args.output_md)


if __name__ == "__main__":
    sys.exit(main())

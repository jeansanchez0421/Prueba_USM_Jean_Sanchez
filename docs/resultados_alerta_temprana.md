# Alerta temprana de deserción: prototipo interpretable
- Fuente: `universidad.duckdb` (solo lectura) | generado 2026-12-21 12:24
- Estudiantes: **3,200**; desertores: **941** (29.41 %, desbalance ≈ 1:2.4).
- Split estratificado: entrenamiento 2,240 | prueba 960 (semilla 42). Tasa de deserción en prueba: 29.38 %.
- Valores faltantes imputados con la mediana: corte1_p1=0, nota_final_p1=0, inasistencias_p1=0, pct_reprobadas_p1=0.
- Niveles de riesgo: **Alto** = puntaje ≥ percentil 80 del entrenamiento (≈ 20 % con mayor riesgo); **Medio** = percentil 50 a 80; **Bajo** = resto.

## 1. Métricas en el conjunto de prueba
Precisión = de los alertados, cuántos desertaron. Recall = de los desertores, cuántos fueron alertados. Referencia de un alertamiento al azar: precisión ≈ 29.4 %, AUC = 0.5.
| modelo | alerta_si | auc_entrenamiento | auc_prueba | VP | FP | FN | VN | precision | recall | f1 | exactitud | alertados |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| Línea base: solo inasistencias | Alto | 0.67 | 0.70 | 94 | 104 | 188 | 574 | 0.47 | 0.33 | 0.39 | 0.70 | 198 |
| Línea base: solo inasistencias | Alto + Medio | 0.67 | 0.70 | 212 | 293 | 70 | 385 | 0.42 | 0.75 | 0.54 | 0.62 | 505 |
| A. Mitad de periodo: corte1 + inasistencias | Alto | 0.67 | 0.70 | 93 | 107 | 189 | 571 | 0.47 | 0.33 | 0.39 | 0.69 | 200 |
| A. Mitad de periodo: corte1 + inasistencias | Alto + Medio | 0.67 | 0.70 | 213 | 290 | 69 | 388 | 0.42 | 0.76 | 0.54 | 0.63 | 503 |
| B. Fin del primer periodo: nota_final + inasistencias + % reprobadas | Alto | 0.67 | 0.70 | 92 | 106 | 190 | 572 | 0.47 | 0.33 | 0.38 | 0.69 | 198 |
| B. Fin del primer periodo: nota_final + inasistencias + % reprobadas | Alto + Medio | 0.67 | 0.70 | 213 | 287 | 69 | 391 | 0.43 | 0.76 | 0.55 | 0.63 | 500 |

**Modelo exportado:** A. Mitad de periodo: corte1 + inasistencias. Regla: se prefiere el modelo A (disponible antes) salvo que el B supere su AUC de prueba en más de 0.02 (A = 0.705, B = 0.704).

## 2. Coeficientes (interpretación)
Coeficientes sobre variables estandarizadas: el odds ratio indica cuánto se multiplica la probabilidad relativa (odds) de desertar cuando la variable sube una desviación estándar.
| modelo | variable | coef_estandarizado | odds_ratio_por_1_DE | desviacion_estandar |
|---|---|---:|---:|---:|
| base_inasistencias | inasistencias_p1 | 0.61 | 1.84 | 2.63 |
| A_mitad_periodo | corte1_p1 | -0.10 | 0.91 | 0.46 |
| A_mitad_periodo | inasistencias_p1 | 0.56 | 1.75 | 2.63 |
| B_fin_primer_periodo | nota_final_p1 | -0.09 | 0.91 | 0.43 |
| B_fin_primer_periodo | inasistencias_p1 | 0.56 | 1.75 | 2.63 |
| B_fin_primer_periodo | pct_reprobadas_p1 | 0.00 | 1.00 | 0.26 |

## 3. Validación fuera de tiempo (no continuidad P → P+1)
Se entrena con estudiantes activos en el primer periodo y su continuidad al siguiente, y se prueba en el periodo posterior, simulando el uso real (el modelo solo ve el pasado). Alerta = nivel Alto.
| modelo | entrena | prueba | tasa_no_continua_prueba_pct | auc_prueba | VP | FP | FN | VN | precision | recall | f1 | exactitud | alertados |
|---|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| A_mitad_periodo | 2025-2 (n=2,576) | 2026-1 (n=2,751) | 17.88 | 0.69 | 170 | 327 | 322 | 1,932 | 0.34 | 0.35 | 0.34 | 0.76 | 497 |
| B_fin_primer_periodo | 2025-2 (n=2,576) | 2026-1 (n=2,751) | 17.88 | 0.69 | 171 | 336 | 321 | 1,923 | 0.34 | 0.35 | 0.34 | 0.76 | 507 |

## 4. Distribución de niveles de riesgo (todos los estudiantes)
| nivel_riesgo | estudiantes | desertores_observados | puntaje_min | puntaje_max | tasa_desercion_observada_pct |
|---|---:|---:|---:|---:|---:|
| Alto | 648 | 314 | 39.76 | 78.72 | 48.46 |
| Medio | 975 | 352 | 26.47 | 39.73 | 36.10 |
| Bajo | 1,577 | 275 | 8.47 | 26.45 | 17.44 |

Archivo para Power BI: `data_lake\gold\alerta_temprana_estudiantes.csv` (3,200 filas). Se relaciona con `dim_estudiante` por `sk_estudiante` (1:1).

## 5. Límites del prototipo
- **Fuga temporal parcial:** `inasistencias` y `nota_final` son acumulados de fin de periodo; solo `corte1` está disponible a mitad del semestre. Para una alerta real se necesita asistencia por sesión con fecha.
- **Etiqueta derivada del estado administrativo:** en estos datos la deserción coincide 100 % con `estado`; si el sistema real registra el estado con retraso, la etiqueta tendrá ruido.
- **Desbalance:** ~29 % desertores. Por eso se reportan precisión y recall en dos puntos de corte, no solo exactitud (alertar a nadie daría ~71 % de exactitud).
- **Censura y exposición:** la cohorte 2026-1 se observa menos periodos; su etiqueta 'no desertor' es menos definitiva. Cohortes 2024-1 a 2025-1 se observan desde 2025-2 (no desde su ingreso).
- **Variables ausentes:** financiación/beca, pagos, trabajo, distancia, uso de plataformas, puntaje de admisión, tutorías. Estrato, programa y edad no mostraron poder discriminante en el análisis 5b.
- **Uso responsable:** el puntaje prioriza acompañamiento; no debe usarse para decisiones sancionatorias. Revisar sesgo por grupo antes de operar y re-entrenar cada periodo.


# Análisis de negocio: evidencia desde la capa Oro
- Fuente: `universidad.duckdb` (solo lectura) | generado 2026-12-21 16:59

## 1. Deserción por cohorte
### 1.1 Periodos en `dim_periodo`
| id_periodo | etiqueta | es_inferido | fecha_inicio | fecha_fin | esta_cerrado | matriculas | estudiantes_cohorte |
|---|---|---:|---|---|---:|---:|---:|
| 2024-1 | 2024 - S1 | Sí |  |  | Sí | 0 | 660 |
| 2024-2 | 2024 - S2 | Sí |  |  | Sí | 0 | 601 |
| 2025-1 | 2025 - S1 | Sí |  |  | Sí | 0 | 654 |
| 2025-2 | 2025 - S2 | No | 2025-08-04 | 2025-12-05 | Sí | 12,865 | 661 |
| 2026-1 | 2026 - S1 | No | 2026-02-02 | 2026-06-05 | Sí | 13,738 | 624 |
| 2026-2 | 2026 - S2 | No | 2026-08-03 | 2026-12-04 | Sí | 11,269 | 0 |

Ventana observada de matrículas: **2025-2, 2026-1, 2026-2**. Último periodo observado: **2026-2**. Los periodos inferidos (2024-1, 2024-2, 2025-1) existen solo como cohortes de ingreso: no hay matrículas registradas en ellos.

### 1.2 Definición operativa
- **Población:** estudiantes de `dim_estudiante` con al menos una matrícula en `fact_matricula` (se excluye el miembro desconocido).
- **Desertor:** estudiante que tuvo matrícula en la ventana observada y **no tiene ninguna matrícula en estado `Activa` en el último periodo observado (2026-2)**. Se usa la matrícula (comportamiento) y no el campo `estado` (registro administrativo); este último se reporta al lado para contrastar.
- **Tasa de deserción** = desertores / estudiantes de la población × 100.
- **Cohorte** = `dim_estudiante.cohorte` (periodo_ingreso normalizado).

### 1.3 Total institucional
| estudiantes_dim | estudiantes_con_matricula | desertores | tasa_desercion_pct |
|---:|---:|---:|---:|
| 3,200 | 3,200 | 941 | 29.41 |

### 1.4 Por cohorte (periodo de ingreso)
| grupo | estudiantes | desertores | tasa_desercion_pct | pct_activo | pct_inactivo | pct_perdida_calidad | z_vs_institucional | es_inferido | periodos_observados_prom |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| 2024-1 | 660 | 215 | 32.58 | 67.42 | 17.88 | 14.70 | 1.79 | Sí | 2.50 |
| 2024-2 | 601 | 194 | 32.28 | 67.72 | 16.31 | 15.97 | 1.55 | Sí | 2.50 |
| 2025-1 | 654 | 207 | 31.65 | 68.35 | 14.53 | 17.13 | 1.26 | Sí | 2.52 |
| 2025-2 | 661 | 203 | 30.71 | 69.29 | 14.83 | 15.89 | 0.74 | No | 2.52 |
| 2026-1 | 624 | 122 | 19.55 | 80.45 | 9.62 | 9.94 | -5.40 | No | 1.80 |

### 1.5 Por programa
| grupo | estudiantes | desertores | tasa_desercion_pct | pct_activo | pct_inactivo | pct_perdida_calidad | z_vs_institucional |
|---|---:|---:|---:|---:|---:|---:|---:|
| Ingeniería Eléctrica (demo) | 409 | 131 | 32.03 | 67.97 | 18.09 | 13.94 | 1.16 |
| Topografía y Geomática (demo) | 419 | 128 | 30.55 | 69.45 | 16.95 | 13.60 | 0.51 |
| Ingeniería Agrícola (demo) | 391 | 119 | 30.43 | 69.57 | 13.81 | 16.62 | 0.44 |
| Administración (demo) | 364 | 110 | 30.22 | 69.78 | 13.74 | 16.48 | 0.34 |
| Arquitectura (demo) | 385 | 114 | 29.61 | 70.39 | 16.88 | 12.73 | 0.09 |
| Derecho (demo) | 393 | 114 | 29.01 | 70.99 | 13.74 | 15.27 | -0.17 |
| Ingeniería de Datos (demo) | 421 | 120 | 28.50 | 71.50 | 14.96 | 13.54 | -0.41 |
| Ingeniería del Agua (demo) | 418 | 105 | 25.12 | 74.88 | 9.09 | 16.03 | -1.92 |

### 1.6 Contraste: definición por matrícula vs. `estado` administrativo
| estado | desertores | no_desertores |
|---|---:|---:|
| Activo | 0 | 2,259 |
| Inactivo | 469 | 0 |
| Pérdida de calidad de estudiante | 472 | 0 |

### 1.7 Deserción entre periodos consecutivos (retención)
Estudiantes con matrícula `Activa` en el periodo P que no tienen ninguna matrícula `Activa` en P+1.
| periodo | siguiente | activos_en_periodo | no_continuan | tasa_no_continuidad_pct |
|---|---|---:|---:|---:|
| 2025-2 | 2026-1 | 2,576 | 449 | 17.43 |
| 2026-1 | 2026-2 | 2,751 | 492 | 17.88 |

**Limitaciones:** las cohortes 2024-1, 2024-2 y 2025-1 solo se observan desde 2025-2 (censura por la izquierda): quien desertó antes de 2025-2 no aparece. No hay datos de grado, por lo que un graduado se contaría como desertor (en pregrado de 6+ semestres ninguna cohorte observada debería haber egresado aún).

## 2. Pregunta 5a: ¿qué asignaturas concentran mayor reprobación y en qué periodos?
- **Tasa de reprobación** = calificaciones con `aprobada = FALSE` / calificaciones con nota × 100. `aprobada` se recalculó en Plata como `nota_final >= 3.0`. Las notas faltantes no entran al denominador.
- Referencia institucional: **36.33 %** (12,775 de 35,166 calificaciones).

- `z_vs_institucional` = (tasa − tasa institucional) / error estándar binomial. Con ~350 calificados por asignatura, solo |z| ≥ 1.96 indica una diferencia que no se explica por azar al 95 %.
- Asignaturas con reprobación significativamente mayor a la institucional: **1 de 96**. Rango de tasas por asignatura: 30.18 % a 42.02 %.

### 2.1 Top 10 por tasa de reprobación (asignaturas con ≥ 30 calificados)
| id_asignatura | asignatura | programa | calificados | reprobados | tasa_reprobacion_pct | promedio_nota | periodos | z_vs_institucional | significativo_95 |
|---|---|---|---:|---:|---:|---:|---:|---:|---:|
| P03-A03 | Asignatura 3 (P03) | Arquitectura (demo) | 357 | 150 | 42.02 | 3.14 | 3 | 2.24 | Sí |
| P08-A05 | Asignatura 5 (P08) | Derecho (demo) | 368 | 149 | 40.49 | 3.18 | 3 | 1.66 | No |
| P05-A12 | Asignatura 12 (P05) | Topografía y Geomática (demo) | 388 | 156 | 40.21 | 3.17 | 3 | 1.59 | No |
| P08-A09 | Asignatura 9 (P08) | Derecho (demo) | 371 | 149 | 40.16 | 3.14 | 3 | 1.53 | No |
| P04-A04 | Asignatura 4 (P04) | Ingeniería Agrícola (demo) | 360 | 144 | 40.00 | 3.13 | 3 | 1.45 | No |
| P07-A05 | Asignatura 5 (P07) | Administración (demo) | 347 | 138 | 39.77 | 3.21 | 3 | 1.33 | No |
| P06-A08 | Asignatura 8 (P06) | Ingeniería del Agua (demo) | 400 | 159 | 39.75 | 3.14 | 3 | 1.42 | No |
| P04-A10 | Asignatura 10 (P04) | Ingeniería Agrícola (demo) | 338 | 134 | 39.64 | 3.16 | 3 | 1.27 | No |
| P03-A02 | Asignatura 2 (P03) | Arquitectura (demo) | 381 | 151 | 39.63 | 3.17 | 3 | 1.34 | No |
| P07-A10 | Asignatura 10 (P07) | Administración (demo) | 323 | 128 | 39.63 | 3.17 | 3 | 1.23 | No |

### 2.2 Top 10 por volumen absoluto de reprobados
| id_asignatura | asignatura | programa | calificados | reprobados | tasa_reprobacion_pct | promedio_nota | periodos | z_vs_institucional | significativo_95 |
|---|---|---|---:|---:|---:|---:|---:|---:|---:|
| P06-A05 | Asignatura 5 (P06) | Ingeniería del Agua (demo) | 407 | 160 | 39.31 | 3.16 | 3 | 1.25 | No |
| P06-A08 | Asignatura 8 (P06) | Ingeniería del Agua (demo) | 400 | 159 | 39.75 | 3.14 | 3 | 1.42 | No |
| P05-A12 | Asignatura 12 (P05) | Topografía y Geomática (demo) | 388 | 156 | 40.21 | 3.17 | 3 | 1.59 | No |
| P08-A12 | Asignatura 12 (P08) | Derecho (demo) | 398 | 156 | 39.20 | 3.19 | 3 | 1.19 | No |
| P01-A03 | Asignatura 3 (P01) | Ingeniería de Datos (demo) | 405 | 152 | 37.53 | 3.20 | 3 | 0.50 | No |
| P05-A03 | Asignatura 3 (P05) | Topografía y Geomática (demo) | 426 | 152 | 35.68 | 3.23 | 3 | -0.28 | No |
| P03-A02 | Asignatura 2 (P03) | Arquitectura (demo) | 381 | 151 | 39.63 | 3.17 | 3 | 1.34 | No |
| P02-A01 | Asignatura 1 (P02) | Ingeniería Eléctrica (demo) | 387 | 151 | 39.02 | 3.17 | 3 | 1.10 | No |
| P03-A03 | Asignatura 3 (P03) | Arquitectura (demo) | 357 | 150 | 42.02 | 3.14 | 3 | 2.24 | Sí |
| P08-A05 | Asignatura 5 (P08) | Derecho (demo) | 368 | 149 | 40.49 | 3.18 | 3 | 1.66 | No |

### 2.3 Desglose por periodo (asignaturas de ambos top 10)
Tasa por periodo (%), calificados por periodo (n), periodos sobre la media institucional (36.33 %) y periodos con exceso estadísticamente significativo (z ≥ 1.96). Periodos: 2025-2, 2026-1, 2026-2. Con ~120 calificados por periodo, el error estándar es ≈ 4.4 puntos, así que diferencias por periodo menores a ~8.6 puntos no son concluyentes.
Regla de patrón: **Persistente** = exceso significativo en 2+ periodos, o sobre la media en todos con z total ≥ 1.96; **Puntual** = un solo periodo significativo; resto = dentro de la variación aleatoria.

| id_asignatura | tasa_2025-2_pct | tasa_2026-1_pct | tasa_2026-2_pct | n_2025-2 | n_2026-1 | n_2026-2 | periodos_sobre_media | periodos_significativos | z_total | patron |
|---|---:|---:|---:|---:|---:|---:|---|---:|---:|---|
| P03-A03 | 42.74 | 41.22 | 42.20 | 117 | 131 | 109 | 3/3 | 0 | 2.24 | Persistente |
| P08-A05 | 36.21 | 44.37 | 39.60 | 116 | 151 | 101 | 2/3 | 1 | 1.66 | Puntual (pico en 2026-1) |
| P05-A12 | 42.03 | 37.67 | 41.35 | 138 | 146 | 104 | 3/3 | 0 | 1.59 | Dentro de la variación aleatoria |
| P08-A09 | 34.65 | 44.68 | 40.78 | 127 | 141 | 103 | 2/3 | 1 | 1.53 | Puntual (pico en 2026-1) |
| P04-A04 | 45.16 | 34.33 | 41.18 | 124 | 134 | 102 | 2/3 | 1 | 1.45 | Puntual (pico en 2025-2) |
| P06-A08 | 40.60 | 48.12 | 30.60 | 133 | 133 | 134 | 2/3 | 1 | 1.42 | Puntual (pico en 2026-1) |
| P03-A02 | 35.25 | 42.96 | 40.17 | 122 | 142 | 117 | 2/3 | 0 | 1.34 | Dentro de la variación aleatoria |
| P07-A05 | 35.00 | 45.86 | 37.23 | 120 | 133 | 94 | 2/3 | 1 | 1.33 | Puntual (pico en 2026-1) |
| P04-A10 | 37.84 | 40.50 | 40.57 | 111 | 121 | 106 | 3/3 | 0 | 1.27 | Dentro de la variación aleatoria |
| P06-A05 | 41.67 | 37.42 | 39.17 | 132 | 155 | 120 | 3/3 | 0 | 1.25 | Dentro de la variación aleatoria |
| P07-A10 | 45.45 | 36.75 | 36.46 | 110 | 117 | 96 | 3/3 | 1 | 1.23 | Puntual (pico en 2025-2) |
| P08-A12 | 39.83 | 35.14 | 43.18 | 118 | 148 | 132 | 2/3 | 0 | 1.19 | Dentro de la variación aleatoria |
| P02-A01 | 39.84 | 37.04 | 40.31 | 123 | 135 | 129 | 3/3 | 0 | 1.10 | Dentro de la variación aleatoria |
| P01-A03 | 42.42 | 36.24 | 33.87 | 132 | 149 | 124 | 1/3 | 0 | 0.50 | Dentro de la variación aleatoria |
| P05-A03 | 40.00 | 34.75 | 31.54 | 155 | 141 | 130 | 1/3 | 0 | -0.28 | Dentro de la variación aleatoria |

### 2.4 Reprobación por periodo y programa
| programa | 2025-2 | 2026-1 | 2026-2 |
|---|---:|---:|---:|
| Administración (demo) | 37.46 | 35.90 | 34.36 |
| Arquitectura (demo) | 36.48 | 38.85 | 35.16 |
| Derecho (demo) | 36.09 | 38.84 | 35.65 |
| Ingeniería Agrícola (demo) | 38.88 | 34.77 | 35.13 |
| Ingeniería Eléctrica (demo) | 37.87 | 34.36 | 35.93 |
| Ingeniería de Datos (demo) | 38.39 | 36.30 | 33.55 |
| Ingeniería del Agua (demo) | 37.23 | 37.94 | 33.17 |
| Topografía y Geomática (demo) | 38.22 | 35.61 | 34.10 |

## 3. Pregunta 5b: ¿qué perfiles tienen mayor riesgo de deserción y qué variables lo anticipan?
Población: estudiantes con matrícula. Se compara la tasa de deserción (definición de la sección 1) y la distribución del `estado` administrativo. Las asociaciones son **correlacionales**, no causales. `z_vs_institucional` compara cada grupo con la tasa institucional: |z| ≥ 1.96 es significativo al 95 %.

### 3.1 Por estrato
| grupo | estudiantes | desertores | tasa_desercion_pct | pct_activo | pct_inactivo | pct_perdida_calidad | z_vs_institucional |
|---:|---:|---:|---:|---:|---:|---:|---:|
| 1 | 499 | 148 | 29.66 | 70.34 | 16.23 | 13.43 | 0.12 |
| 2 | 539 | 154 | 28.57 | 71.43 | 12.43 | 16.14 | -0.43 |
| 3 | 1,127 | 329 | 29.19 | 70.81 | 14.02 | 15.17 | -0.16 |
| 4 | 516 | 167 | 32.36 | 67.64 | 18.22 | 14.15 | 1.47 |
| 5 | 519 | 143 | 27.55 | 72.45 | 13.29 | 14.26 | -0.93 |

### 3.2 Por programa
| grupo | estudiantes | desertores | tasa_desercion_pct | pct_activo | pct_inactivo | pct_perdida_calidad | z_vs_institucional |
|---|---:|---:|---:|---:|---:|---:|---:|
| Administración (demo) | 364 | 110 | 30.22 | 69.78 | 13.74 | 16.48 | 0.34 |
| Arquitectura (demo) | 385 | 114 | 29.61 | 70.39 | 16.88 | 12.73 | 0.09 |
| Derecho (demo) | 393 | 114 | 29.01 | 70.99 | 13.74 | 15.27 | -0.17 |
| Ingeniería Agrícola (demo) | 391 | 119 | 30.43 | 69.57 | 13.81 | 16.62 | 0.44 |
| Ingeniería Eléctrica (demo) | 409 | 131 | 32.03 | 67.97 | 18.09 | 13.94 | 1.16 |
| Ingeniería de Datos (demo) | 421 | 120 | 28.50 | 71.50 | 14.96 | 13.54 | -0.41 |
| Ingeniería del Agua (demo) | 418 | 105 | 25.12 | 74.88 | 9.09 | 16.03 | -1.92 |
| Topografía y Geomática (demo) | 419 | 128 | 30.55 | 69.45 | 16.95 | 13.60 | 0.51 |

### 3.3 Por modalidad
| grupo | estudiantes | desertores | tasa_desercion_pct | pct_activo | pct_inactivo | pct_perdida_calidad | z_vs_institucional |
|---|---:|---:|---:|---:|---:|---:|---:|
| Presencial | 3,200 | 941 | 29.41 | 70.59 | 14.66 | 14.75 | 0.00 |

_Solo existe un valor de modalidad en los datos (Presencial): esta variable no puede discriminar el riesgo._

### 3.4 Por cohorte
| grupo | estudiantes | desertores | tasa_desercion_pct | pct_activo | pct_inactivo | pct_perdida_calidad | z_vs_institucional |
|---|---:|---:|---:|---:|---:|---:|---:|
| 2024-1 | 660 | 215 | 32.58 | 67.42 | 17.88 | 14.70 | 1.79 |
| 2024-2 | 601 | 194 | 32.28 | 67.72 | 16.31 | 15.97 | 1.55 |
| 2025-1 | 654 | 207 | 31.65 | 68.35 | 14.53 | 17.13 | 1.26 |
| 2025-2 | 661 | 203 | 30.71 | 69.29 | 14.83 | 15.89 | 0.74 |
| 2026-1 | 624 | 122 | 19.55 | 80.45 | 9.62 | 9.94 | -5.40 |

### 3.5 Por rango de edad
| grupo | estudiantes | desertores | tasa_desercion_pct | pct_activo | pct_inactivo | pct_perdida_calidad | z_vs_institucional |
|---|---:|---:|---:|---:|---:|---:|---:|
| 18-20 | 516 | 140 | 27.13 | 72.87 | 13.18 | 13.95 | -1.13 |
| 21-24 | 1,093 | 325 | 29.73 | 70.27 | 13.63 | 16.10 | 0.23 |
| 25-29 | 1,311 | 400 | 30.51 | 69.49 | 16.55 | 13.96 | 0.88 |
| 30+ | 269 | 71 | 26.39 | 73.61 | 12.27 | 14.13 | -1.09 |
| Desconocido | 11 | 5 | 45.45 | 54.55 | 18.18 | 27.27 | 1.17 |

### 3.6 Variables académicas por quintil (tasa de deserción)
Quintiles calculados sobre todos los estudiantes con dato (Q1 = valores más bajos).
**Promedio nota_final (todo el historial)**
| quintil | rango_min | rango_max | estudiantes | desertores | tasa_desercion_pct |
|---|---:|---:|---:|---:|---:|
| Q1 | 1.66 | 2.89 | 642 | 312 | 48.60 |
| Q2 | 2.89 | 3.12 | 641 | 218 | 34.01 |
| Q3 | 3.12 | 3.30 | 639 | 152 | 23.79 |
| Q4 | 3.31 | 3.50 | 654 | 149 | 22.78 |
| Q5 | 3.50 | 4.20 | 624 | 110 | 17.63 |

**Inasistencias promedio por asignatura (historial)**
| quintil | rango_min | rango_max | estudiantes | desertores | tasa_desercion_pct |
|---|---:|---:|---:|---:|---:|
| Q1 | 0.90 | 3.77 | 640 | 85 | 13.28 |
| Q2 | 3.78 | 5.00 | 653 | 122 | 18.68 |
| Q3 | 5.07 | 6.38 | 628 | 171 | 27.23 |
| Q4 | 6.40 | 8.10 | 639 | 229 | 35.84 |
| Q5 | 8.11 | 15.60 | 640 | 334 | 52.19 |

**% asignaturas reprobadas (historial)**
| quintil | rango_min | rango_max | estudiantes | desertores | tasa_desercion_pct |
|---|---:|---:|---:|---:|---:|
| Q1 | 0.00 | 0.20 | 731 | 205 | 28.04 |
| Q2 | 0.21 | 0.30 | 586 | 106 | 18.09 |
| Q3 | 0.31 | 0.40 | 680 | 185 | 27.21 |
| Q4 | 0.42 | 0.56 | 604 | 143 | 23.68 |
| Q5 | 0.57 | 1.00 | 599 | 302 | 50.42 |

**Promedio nota_final (primer periodo observado)**
| quintil | rango_min | rango_max | estudiantes | desertores | tasa_desercion_pct |
|---|---:|---:|---:|---:|---:|
| Q1 | 1.62 | 2.82 | 646 | 279 | 43.19 |
| Q2 | 2.82 | 3.08 | 639 | 221 | 34.59 |
| Q3 | 3.08 | 3.32 | 635 | 170 | 26.77 |
| Q4 | 3.33 | 3.56 | 649 | 154 | 23.73 |
| Q5 | 3.56 | 4.58 | 631 | 117 | 18.54 |

**Inasistencias promedio (primer periodo observado)**
| quintil | rango_min | rango_max | estudiantes | desertores | tasa_desercion_pct |
|---|---:|---:|---:|---:|---:|
| Q1 | 0.00 | 3.60 | 640 | 94 | 14.69 |
| Q2 | 3.67 | 5.00 | 669 | 123 | 18.39 |
| Q3 | 5.20 | 6.50 | 636 | 179 | 28.14 |
| Q4 | 6.60 | 8.25 | 630 | 238 | 37.78 |
| Q5 | 8.33 | 16.00 | 625 | 307 | 49.12 |

**% reprobadas (primer periodo observado)**
| quintil | rango_min | rango_max | estudiantes | desertores | tasa_desercion_pct |
|---|---:|---:|---:|---:|---:|
| Q1 | 0.00 | 0.20 | 1,154 | 252 | 21.84 |
| Q2 | 0.25 | 0.25 | 268 | 85 | 31.72 |
| Q3 | 0.33 | 0.40 | 653 | 180 | 27.57 |
| Q4 | 0.50 | 0.60 | 646 | 208 | 32.20 |
| Q5 | 0.67 | 1.00 | 479 | 216 | 45.09 |

### 3.7 Desertores vs. no desertores: ¿qué variable separa más?
Diferencia estandarizada (d de Cohen = diferencia de medias / desviación combinada). |d| ≥ 0.8 es un efecto grande, 0.5 mediano, 0.2 pequeño. Se ordena por |d|.
| variable | media_desertores | media_no_desertores | diferencia | d_cohen | n_desertores | n_no_desertores |
|---|---:|---:|---:|---:|---:|---:|
| Inasistencias promedio por asignatura (historial) | 7.19 | 5.52 | 1.67 | 0.71 | 941 | 2,259 |
| Inasistencias promedio (primer periodo observado) | 7.17 | 5.52 | 1.65 | 0.66 | 941 | 2,259 |
| Promedio nota_final (todo el historial) | 3.06 | 3.24 | -0.18 | -0.52 | 941 | 2,259 |
| % asignaturas reprobadas (historial) | 0.44 | 0.35 | 0.09 | 0.44 | 941 | 2,259 |
| Promedio nota_final (primer periodo observado) | 3.06 | 3.25 | -0.18 | -0.42 | 941 | 2,259 |
| % reprobadas (primer periodo observado) | 0.44 | 0.35 | 0.09 | 0.36 | 941 | 2,259 |
| % matrículas retiradas/canceladas (historial) | 0.07 | 0.06 | 0.01 | 0.13 | 941 | 2,259 |
| % retiradas/canceladas (primer periodo observado) | 0.08 | 0.06 | 0.01 | 0.12 | 941 | 2,259 |
| Estrato | 3.00 | 3.01 | -0.00 | -0.00 | 941 | 2,259 |

Variables categóricas: brecha entre la categoría con mayor y menor tasa de deserción (grupos con ≥ 30 estudiantes).
| variable | categorias | tasa_max_pct | tasa_min_pct | brecha_pp | grupo_mayor_riesgo |
|---|---:|---:|---:|---:|---|
| cohorte | 5 | 32.58 | 19.55 | 13.03 | 2024-1 |
| programa | 8 | 32.03 | 25.12 | 6.91 | Ingeniería Eléctrica (demo) |
| estrato | 5 | 32.36 | 27.55 | 4.81 | 4.0 |
| rango_edad | 4 | 30.51 | 26.39 | 4.12 | 25-29 |
| modalidad | 1 |  |  |  | N/A (una sola categoría) |

Lectura: la brecha por cohorte refleja sobre todo el tiempo de exposición (la cohorte 2026-1 se observa ~1.8 periodos frente a ~2.5 de las demás), no necesariamente un menor riesgo. Las variables del primer periodo observado se miden antes de que el estudiante deje de matricularse, por lo que son las que pueden anticipar la deserción.

### 3.8 Por estado administrativo (Activo vs. Inactivo vs. Pérdida de calidad)
| estado | estudiantes | promedio_nota | inasistencias_prom | pct_reprobadas | pct_retiro_cancelacion | promedio_nota_p1 | inasistencias_p1 | estrato_prom |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| Activo | 2,259 | 3.24 | 5.52 | 35.05 | 6.38 | 3.25 | 5.52 | 3.01 |
| Inactivo | 469 | 3.06 | 7.07 | 43.88 | 7.77 | 3.07 | 7.09 | 3.01 |
| Pérdida de calidad de estudiante | 472 | 3.06 | 7.30 | 43.97 | 7.02 | 3.06 | 7.26 | 3.00 |

## 4. Revisión rápida de calidad
### 4.1 Cuarentena por tabla y motivo (tabla `calidad_resumen` en DuckDB)
| tabla | motivo_rechazo | filas |
|---|---|---:|
| calificaciones | NOTA_FUERA_DE_RANGO | 89 |
| calificaciones | MATRICULA_EN_CUARENTENA | 52 |
| estudiantes | DUPLICADO_PERSONA | 60 |
| matriculas | DUPLICADO_EXACTO | 496 |
| matriculas | ASIGNATURA_HUERFANA | 60 |
| matriculas | DUPLICADO_TRAS_NORMALIZACION | 21 |
| matriculas | DUPLICADO_CLAVE_CONFLICTO | 1 |
| TOTAL |  | 779 |

Verificación contra los archivos físicos `silver/cuarentena_*.parquet`: 779 registros; desglose **idéntico** al de `calidad_resumen`.

### 4.2 Notas vacías por estado de la matrícula
| estado_nota | estado_matricula | id_periodo | esta_cerrado | filas |
|---|---|---|---:|---:|
| NOTA_FALTANTE_REVISAR | Activa | 2025-2 | Sí | 46 |
| NOTA_FALTANTE_REVISAR | Activa | 2026-1 | Sí | 36 |
| NOTA_FALTANTE_REVISAR | Activa | 2026-2 | Sí | 38 |

| marca | activa | retirada | cancelada | total |
|---|---:|---:|---:|---:|
| NOTA_FALTANTE_REVISAR | 120 | 0 | 0 | 120 |

| estado_matricula | matriculas | con_registro_calificacion |
|---|---:|---:|
| Activa | 35,374 | 35,286 |
| Cancelada | 1,311 | 0 |
| Retirada | 1,187 | 0 |


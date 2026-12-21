# Especificación del reporte Power BI

**Fuente:** carpeta `data_lake/gold/` generada por `python -m src.run_pipeline` y `python -m src.alerta_temprana`. Todos los datos son ficticios y no contienen PII en claro.
**Valores de control:** las cifras de esta especificación salen de la ejecución del 2026-12-21. Si después de cargar el modelo las tarjetas no muestran estos valores, el modelo está mal armado.

## 1. Carga de datos (Power Query)

1. **Obtener datos → Texto/CSV**: cargar cada archivo de `data_lake/gold/` (UTF-8, delimitador coma).

   | Consulta | Archivo | Filas esperadas |
   |---|---|---:|
   | `fact_matricula` | fact_matricula.csv | 37,872 |
   | `fact_calificacion` | fact_calificacion.csv | 35,286 |
   | `dim_estudiante` | dim_estudiante.csv | 3,201 |
   | `dim_programa` | dim_programa.csv | 9 |
   | `dim_asignatura` | dim_asignatura.csv | 97 |
   | `dim_docente` | dim_docente.csv | 61 |
   | `dim_periodo` | dim_periodo.csv | 7 |
   | `calidad_resumen` | calidad_resumen.csv | (resumen de reglas) |
   | `alerta_temprana_estudiantes` | alerta_temprana_estudiantes.csv | 3,200 |

2. **Configuración regional (crítico en Windows en español):** los CSV usan punto decimal y `True/False`. Hay dos formas de resolverlo:
   - En **Archivo → Opciones → Archivo actual → Configuración regional**, poner *Inglés (Estados Unidos)*.
   - O, en cada columna numérica, usar *Cambiar tipo → Usar configuración regional → Inglés (EE. UU.)*.

   Si no se hace, `3.7` se leerá como `37`.
3. **Tablas de rol** (clic derecho → *Referencia*, para no duplicar la lectura del archivo):
   - `dim_cohorte`: referencia de `dim_periodo`. Renombrar las columnas con el prefijo `cohorte_`: `sk_periodo` pasa a `sk_cohorte`, `id_periodo` a `cohorte`, `etiqueta` a `cohorte_etiqueta` y `es_inferido` a `cohorte_es_inferida`.
   - `dim_programa_estudiante`: referencia de `dim_programa`. Renombrar `sk_programa` a `sk_programa_estudiante` y `nombre` a `programa_estudiante`.
4. **Tipos:**
   - `sk_*`: número entero.
   - `nota_final`, `corte1-3`, `puntaje`, `inasistencias_p1`: número decimal.
   - `aprobada`, `es_*`, `tiene_*`: verdadero/falso.
   - `fecha_*`: fecha.
5. **Orden:** ordenar `dim_periodo[etiqueta]` por `dim_periodo[orden]` y `dim_cohorte[cohorte_etiqueta]` por su columna `orden` (*Herramientas de columnas → Ordenar por columna*).
6. **Alternativa a los CSV:** los mismos datos están en Parquet (`Parquet.Document(File.Contents(ruta))`) y en `universidad.duckdb` (conector ODBC de DuckDB). Los CSV se recomiendan por simplicidad y portabilidad.

## 2. Modelo estrella: relaciones

Todas las relaciones son de **muchos a uno (*:1)**, con filtro en **dirección única** desde la dimensión hacia el hecho. Ninguna es bidireccional.

| # | Desde (lado *) | Hacia (lado 1) | Cardinalidad | Activa | Propósito |
|---|---|---|---|---|---|
| 1 | `fact_matricula[sk_estudiante]` | `dim_estudiante[sk_estudiante]` | *:1 | Sí | |
| 2 | `fact_matricula[sk_asignatura]` | `dim_asignatura[sk_asignatura]` | *:1 | Sí | |
| 3 | `fact_matricula[sk_programa]` | `dim_programa[sk_programa]` | *:1 | Sí | Programa que ofrece la asignatura |
| 4 | `fact_matricula[sk_docente]` | `dim_docente[sk_docente]` | *:1 | Sí | |
| 5 | `fact_matricula[sk_periodo]` | `dim_periodo[sk_periodo]` | *:1 | Sí | Periodo académico |
| 6-10 | `fact_calificacion[sk_estudiante, sk_asignatura, sk_programa, sk_docente, sk_periodo]` | las mismas dimensiones | *:1 | Sí | |
| 11 | `dim_estudiante[sk_periodo_ingreso]` | `dim_cohorte[sk_cohorte]` | *:1 | Sí | Cohorte de ingreso (rol de dim_periodo) |
| 12 | `dim_estudiante[sk_programa]` | `dim_programa_estudiante[sk_programa_estudiante]` | *:1 | Sí | Programa del estudiante (rol de dim_programa) |
| 13 | `alerta_temprana_estudiantes[sk_estudiante]` | `dim_estudiante[sk_estudiante]` | *:1 | Sí | Puntaje de riesgo. Power BI puede proponer 1:1: cambiarlo a *:1 con dirección única |
| — | `calidad_resumen` | (sin relación) | — | — | Tabla desconectada para la página de calidad |

Notas de diseño:
- **Sin relación entre hechos:** `fact_calificacion` y `fact_matricula` no se relacionan entre sí; comparten dimensiones (granos distintos).
- **Por qué hay tablas de rol:** existen `dim_cohorte` y `dim_programa_estudiante` para evitar caminos ambiguos. Por ejemplo, `dim_programa → dim_estudiante → fact` competiría con `dim_programa → fact`. Por eso cada rol tiene su propia tabla y no hace falta `USERELATIONSHIP`.
- **Alcance de los filtros:** como el filtro va de la dimensión al hecho, un segmentador de `dim_periodo` no cambia la tasa de deserción, que es un indicador por cohorte. Este comportamiento es intencional.
- **Ocultar en la vista de informe:**
  - todas las columnas `sk_*`;
  - `estudiante_key` y `documento_hash`;
  - la fila del miembro desconocido (`sk = -1`), con un filtro de nivel de página o de objeto visual `sk_estudiante <> -1` donde aplique.

```
dim_cohorte ─┐                      ┌─ dim_programa ─┐
             ▼                      │                ▼
dim_programa_estudiante ─▶ dim_estudiante ─▶ fact_matricula ◀─ dim_periodo, dim_asignatura, dim_docente
                               │   ▲        fact_calificacion ◀─ (las mismas dimensiones)
                               │   └── alerta_temprana_estudiantes
calidad_resumen (desconectada)
```

## 3. Medidas DAX (copiar y pegar)

Crear una tabla vacía `_Medidas` (*Inicio → Especificar datos*) y agregar ahí las medidas. El valor esperado de cada tarjeta sin filtros va en el comentario.

```dax
// ===================== Matrícula =====================
Total Matrículas =
COUNTROWS ( fact_matricula )                                   // 37,872

Matrículas Activas =
CALCULATE ( [Total Matrículas], fact_matricula[es_activa] = TRUE () )   // 35,374

Matrículas Retiradas o Canceladas =
CALCULATE ( [Total Matrículas], fact_matricula[es_retiro_o_cancelacion] = TRUE () )  // 2,498

% Retiro o Cancelación =
DIVIDE ( [Matrículas Retiradas o Canceladas], [Total Matrículas] )

Estudiantes Activos =
// Estudiantes con al menos una matrícula Activa en el contexto (p. ej. el periodo seleccionado)
CALCULATE (
    DISTINCTCOUNT ( fact_matricula[sk_estudiante] ),
    fact_matricula[es_activa] = TRUE ()
)                                                              // 3,200 total | 2026-2: 2,259

Estudiantes con Estado Activo =
// Estado administrativo actual del estudiante (no depende del periodo)
CALCULATE ( COUNTROWS ( dim_estudiante ), dim_estudiante[estado] = "Activo" )   // 2,259

// ===================== Rendimiento =====================
Nota Promedio =
AVERAGE ( fact_calificacion[nota_final] )                      // 3.22 (blancos excluidos)

Calificaciones con Nota =
CALCULATE ( COUNTROWS ( fact_calificacion ), fact_calificacion[tiene_nota] = TRUE () )  // 35,166

Aprobadas =
CALCULATE (
    COUNTROWS ( fact_calificacion ),
    fact_calificacion[tiene_nota] = TRUE (),
    fact_calificacion[aprobada] = TRUE ()
)                                                              // 22,391

Reprobadas =
// tiene_nota es obligatorio: en DAX BLANK() = FALSE() es verdadero y contaría las notas faltantes
CALCULATE (
    COUNTROWS ( fact_calificacion ),
    fact_calificacion[tiene_nota] = TRUE (),
    fact_calificacion[aprobada] = FALSE ()
)                                                              // 12,775

Tasa de Aprobación =
DIVIDE ( [Aprobadas], [Calificaciones con Nota] )              // 63.67 %

Tasa de Reprobación =
DIVIDE ( [Reprobadas], [Calificaciones con Nota] )             // 36.33 %

Tasa de Reprobación Institucional =
CALCULATE ( [Tasa de Reprobación], REMOVEFILTERS () )          // línea de referencia

Z Reprobación vs Institucional =
// > 1.96: la asignatura/periodo reprueba significativamente más que el promedio (95 %)
VAR p  = [Tasa de Reprobación]
VAR p0 = [Tasa de Reprobación Institucional]
VAR n  = [Calificaciones con Nota]
RETURN IF ( n > 0, DIVIDE ( p - p0, SQRT ( p0 * ( 1 - p0 ) / n ) ) )

Promedio Ponderado por Créditos =
DIVIDE (
    SUM ( fact_calificacion[puntos_ponderados] ),
    CALCULATE ( SUM ( fact_calificacion[creditos] ), fact_calificacion[tiene_nota] = TRUE () )
)

Notas Faltantes por Revisar =
CALCULATE (
    COUNTROWS ( fact_calificacion ),
    fact_calificacion[estado_nota] = "NOTA_FALTANTE_REVISAR"
)                                                              // 120

// ===================== Deserción =====================
// Definición: estudiante con matrícula en la ventana observada (2025-2 a 2026-2) y sin ninguna
// matrícula Activa en el último periodo observado (2026-2). Columna precalculada en el pipeline.
Estudiantes Población Deserción =
CALCULATE ( COUNTROWS ( dim_estudiante ), dim_estudiante[tiene_matriculas] = TRUE () )   // 3,200

Desertores =
CALCULATE (
    COUNTROWS ( dim_estudiante ),
    dim_estudiante[tiene_matriculas] = TRUE (),
    dim_estudiante[es_desertor] = TRUE ()
)                                                              // 941

Tasa de Deserción por Cohorte =
// Usar con dim_cohorte[cohorte_etiqueta] o dim_programa_estudiante[programa_estudiante] en el eje
DIVIDE ( [Desertores], [Estudiantes Población Deserción] )     // 29.41 % | 2026-1: 19.55 %

Tasa de Deserción Institucional =
CALCULATE (
    [Tasa de Deserción por Cohorte],
    REMOVEFILTERS ( dim_cohorte ),
    REMOVEFILTERS ( dim_programa_estudiante ),
    REMOVEFILTERS ( dim_estudiante )
)                                                              // 29.41 %

Periodos Observados Promedio =
CALCULATE (
    AVERAGE ( dim_estudiante[periodos_matriculados] ),
    dim_estudiante[tiene_matriculas] = TRUE ()
)                                                              // 2024-1..2025-2 ≈ 2.5 | 2026-1 = 1.8

// ===================== Alerta temprana =====================
Estudiantes Riesgo Alto =
CALCULATE ( COUNTROWS ( alerta_temprana_estudiantes ), alerta_temprana_estudiantes[nivel_riesgo] = "Alto" )  // 620

Deserción Observada en Riesgo Alto =
CALCULATE (
    DIVIDE (
        CALCULATE ( COUNTROWS ( alerta_temprana_estudiantes ), alerta_temprana_estudiantes[desercion_observada] = TRUE () ),
        COUNTROWS ( alerta_temprana_estudiantes )
    ),
    alerta_temprana_estudiantes[nivel_riesgo] = "Alto"
)                                                              // 48.06 %

// ===================== Calidad de datos =====================
Registros en Cuarentena =
CALCULATE ( SUM ( calidad_resumen[filas_afectadas] ), calidad_resumen[regla] = "FILAS_CUARENTENA" )   // 779

Registros en Plata =
CALCULATE ( SUM ( calidad_resumen[filas_afectadas] ), calidad_resumen[regla] = "FILAS_PLATA" )        // 76,525

% Registros en Cuarentena =
DIVIDE ( [Registros en Cuarentena], [Registros en Plata] + [Registros en Cuarentena] )               // 1.01 %

Filas por Regla de Cuarentena =
CALCULATE ( SUM ( calidad_resumen[filas_afectadas] ), calidad_resumen[accion] = "CUARENTENA" )

Filas Normalizadas o Marcadas =
CALCULATE (
    SUM ( calidad_resumen[filas_afectadas] ),
    calidad_resumen[accion] IN { "NORMALIZADO", "MARCADO", "INFERIDO" }
)
```

**Formato:**
- Tasas y `%`: porcentaje con 2 decimales.
- `Nota Promedio`: decimal con 2 decimales.
- `Z Reprobación…`: decimal con 2 decimales y formato condicional (rojo si es ≥ 1.96).

## 4. Páginas del reporte

Se usa un tema institucional sobrio, con un color de acento para "riesgo" y gris para "referencia". En cada página va un texto con la definición de los indicadores que muestra.

### Página 1. Resumen y Matrícula
- **Segmentadores:** `dim_periodo[etiqueta]`, `dim_programa[nombre]`, `fact_matricula[estado]`.
- **Fila de tarjetas:**
  - Total Matrículas
  - Estudiantes Activos
  - Nota Promedio
  - Tasa de Aprobación
  - Tasa de Deserción Institucional
  - % Registros en Cuarentena
- **Columnas agrupadas:** matrículas por `dim_periodo[etiqueta]` (eje), con `fact_matricula[estado]` como leyenda.
- **Barras horizontales:** `Total Matrículas` por `dim_programa[nombre]`, con información sobre herramientas `Estudiantes Activos`.
- **Matriz:** `dim_programa[nombre]` × `dim_periodo[etiqueta]`, con valores `Total Matrículas` y `% Retiro o Cancelación`.
- **Nota al pie:** "Matrícula = registro estudiante-asignatura-periodo depurado (sin duplicados ni asignaturas inexistentes)".

### Página 2. Rendimiento y Reprobación (pregunta 5a)
- **Segmentadores:** `dim_periodo[etiqueta]`, `dim_programa[nombre]`.
- **Tarjetas:** Nota Promedio, Tasa de Reprobación, Reprobadas, Notas Faltantes por Revisar.
- **Tabla Top 10 de asignaturas:**
  - columnas: `dim_asignatura[id_asignatura]`, `dim_asignatura[nombre]`, `dim_programa[nombre]`, `Calificaciones con Nota`, `Reprobadas`, `Tasa de Reprobación` y `Z Reprobación vs Institucional`;
  - filtro *N superior* = 10 por `Tasa de Reprobación`, con `Calificaciones con Nota` ≥ 30;
  - formato condicional en Z.
- **Mapa de calor (matriz):** `dim_asignatura[id_asignatura]` × `dim_periodo[etiqueta]`, con valor `Tasa de Reprobación` y fondo de color en escala. Muestra si el problema es persistente o puntual.
- **Líneas:** `Tasa de Reprobación` por `dim_periodo[etiqueta]`, con leyenda `dim_programa[nombre]` y línea constante `Tasa de Reprobación Institucional`.
- **Texto clave:** "Solo P03-A03 supera significativamente la tasa institucional (42.02 %, z = 2.24). Las demás diferencias están dentro de la variación aleatoria".

### Página 3. Deserción por Cohorte y Riesgo (pregunta 5b)
- **Segmentadores:** `dim_cohorte[cohorte_etiqueta]`, `dim_programa_estudiante[programa_estudiante]`, `dim_estudiante[estrato]`.
- **Tarjetas:** Estudiantes Población Deserción, Desertores, Tasa de Deserción por Cohorte, Estudiantes Riesgo Alto.
- **Columnas:** `Tasa de Deserción por Cohorte` por `dim_cohorte[cohorte_etiqueta]`, con información sobre herramientas `Periodos Observados Promedio` y línea de referencia `Tasa de Deserción Institucional`.
  - Las barras de cohortes inferidas (`cohorte_es_inferida`) van en otro tono.
  - Nota: "la cohorte 2026-1 se observa solo ~1.8 periodos; su tasa menor refleja menor exposición".
- **Barras:** `Tasa de Deserción por Cohorte` por `dim_programa_estudiante[programa_estudiante]`.
- **Columnas apiladas al 100 %:** `dim_estudiante[estado]` por `dim_estudiante[estrato]`. Muestra que el estrato no discrimina.
- **Dispersión:** eje X `alerta_temprana_estudiantes[inasistencias_p1]`, eje Y `alerta_temprana_estudiantes[corte1_p1]`, leyenda `nivel_riesgo`, detalle `sk_estudiante`.
- **Tabla de priorización:**
  - columnas: `alerta_temprana_estudiantes[nivel_riesgo]`, `puntaje`, `dim_estudiante[cohorte]`, `programa_estudiante`, `inasistencias_p1` y `corte1_p1`;
  - filtro `nivel_riesgo = "Alto"`;
  - solo seudónimos. Este visual es **solo para el rol Bienestar** (ver RLS).
- **Texto clave:** "Inasistencias en el primer periodo es la variable con mayor separación (d de Cohen 0.66). Estrato, programa y edad no discriminan".

### Página 4. Calidad de Datos y Cuarentena
- **Tarjetas:** Registros en Plata, Registros en Cuarentena, % Registros en Cuarentena, Notas Faltantes por Revisar.
- **Barras apiladas:** `Filas por Regla de Cuarentena` con eje `calidad_resumen[tabla]` y leyenda `calidad_resumen[regla]`.
- **Tabla:**
  - columnas: `calidad_resumen[tabla]`, `regla`, `accion`, `filas_afectadas`, `filas_entrada`, `pct` y `descripcion`;
  - filtro `accion ≠ "CONTEO"`.
- **Matriz de notas faltantes:** `dim_periodo[etiqueta]` × `fact_matricula[estado]`, con valor `Notas Faltantes por Revisar`. Muestra que las 120 son Activas, repartidas en 46, 36 y 38 por periodo.
- **Texto con la lista de cuarentena:**
  - matrículas: 496 duplicados exactos, 60 asignaturas inexistentes (ZZ-A99), 21 duplicados tras normalizar el periodo y 1 conflicto de clave;
  - calificaciones: 89 notas fuera de [0, 5] y 52 de matrículas en cuarentena;
  - estudiantes: 60 personas duplicadas.

## 5. Seguridad en Power BI
- **RLS:** crear el rol `Analitica` sin acceso a la tabla de priorización (ocultar la página 3 o el visual) y el rol `Bienestar` con acceso completo.
- **Datos personales:** no se publican columnas con PII; `dim_estudiante` solo trae seudónimos y valores enmascarados.
- **Publicación:** área de trabajo con acceso por grupo de seguridad. Exportación de datos deshabilitada para el rol `Analitica`.
- **Actualización:** puerta de enlace en modo personal o estándar apuntando a `data_lake/gold/`, programada después de la ejecución nocturna del pipeline (`--mode incremental`).

# Documento técnico: arquitectura, calidad y seguridad

## 1. Arquitectura

```
 API académica (mock)                           Consumo
 /auth/token  /api/v1/{recurso}                 Power BI / DuckDB / SQL
        │  HTTPS (en producción)                       ▲
        ▼                                              │
 ┌──────────────┐   ┌──────────────┐   ┌───────────────┴──┐   ┌──────────────────────┐
 │ extract.py   │──▶│ BRONCE       │──▶│ PLATA            │──▶│ ORO                  │
 │ token, 429,  │   │ JSONL.gz     │   │ Parquet tipado   │   │ Estrella: 5 dim +    │
 │ backoff,     │   │ crudo +      │   │ + cuarentena     │   │ 2 hechos (Parquet,   │
 │ paginación,  │   │ metadatos +  │   │ + calidad_resumen│   │ CSV, universidad.    │
 │ watermarks   │   │ manifest     │   │ (PII restringida)│   │ duckdb) sin PII clara│
 └──────────────┘   └──────────────┘   └──────────────────┘   └──────────────────────┘
        │                                                            │
        └──── logs/pipeline.jsonl · data_lake/runs/{run_id}.json ────┘ (trazabilidad)
```

`run_pipeline.py` orquesta: extract → bronze → silver → gold → pytest → resumen.

## 2. Decisiones y justificación

| Decisión | Alternativa descartada | Motivo |
|---|---|---|
| Python + pandas + DuckDB | Spark | El volumen (~77 mil filas) no justifica un clúster. DuckDB ofrece SQL analítico en un solo archivo, que Power BI puede leer por ODBC o a través de los CSV y Parquet. |
| Bronce en JSON Lines comprimido | Parquet en Bronce | La API entrega tipos mezclados (`nota_final` como número, `"3,5"` o `null`). JSONL conserva el valor exacto sin coerción. Parquet se usa desde Plata. |
| Plata se recalcula completa desde Bronce | Merge incremental en Plata | Es simple y determinista: la misma Bronce produce la misma Plata. Con este volumen tarda unos 4 s. |
| Throttle preventivo (55/min) además del manejo de 429 | Solo reaccionar al 429 | Evita castigar a la API. El 429 queda como segunda línea de defensa y respeta `Retry-After`. |
| Claves sustitutas deterministas + miembro `-1` | Claves naturales en hechos | Mantiene el estándar del modelo estrella. Una FK faltante nunca elimina un hecho, y la reconstrucción es idempotente. |
| Cuarentena en lugar de borrar | Corregir o eliminar en silencio | El enunciado pide no arreglar los datos en silencio. Cada fila rechazada conserva su JSON original y su motivo. |

## 3. Extracción e idempotencia

- **Token:** se renueva 30 s antes de `expires_in`. Si llega un 401 a mitad de la extracción, el cliente se re-autentica (máximo 2 veces). Si las credenciales son inválidas, falla de inmediato sin reintentar.
- **Errores 5xx y de red:** se reintentan hasta 6 veces con backoff exponencial y *equal jitter*: espera = techo/2 + U(0, techo/2), con techo = min(60, 2^n) s.
- **Paginación:** usa `page_size=500` y valida que `total` no cambie entre páginas y que el número de filas recibidas sea igual a `total`.
- **Incremental:** el watermark es el máximo de `fecha_modificacion` por recurso. Avanza solo después de persistir en Bronce y nunca retrocede. La API filtra con `>=`, así que las filas del borde se vuelven a traer, y Plata las resuelve tomando la versión más reciente por clave.
- **Idempotencia:**
  1. Bronce no reescribe un snapshot cuyo SHA-256 es igual al último.
  2. Plata conserva, para cada clave, solo las filas del snapshot más reciente que la trae.
  3. Oro y DuckDB se reconstruyen completos, y la base se reemplaza de forma atómica.
  4. Verificado: después de full, full e incremental, el contenido de Oro queda idéntico.
- **Limitación:** la API no expone borrados. Un registro eliminado en el origen seguiría en Plata. Para cubrirlo habría que hacer una carga full periódica y comparar contra ella (reconciliación).

## 4. Reglas de calidad (Plata)

Hay cuatro acciones posibles:
- **CUARENTENA:** la fila sale de Plata.
- **NORMALIZADO:** el valor se corrige de forma determinística.
- **MARCADO:** la fila se conserva y queda una marca en `calidad_registros.parquet`.
- **INFERIDO:** se deriva un valor faltante y la fila lleva una bandera.

Todas las reglas quedan contadas en `silver/calidad_resumen.csv`, también disponible como tabla `calidad_resumen` en DuckDB.

| Tabla | Regla | Acción | Filas | Tratamiento |
|---|---|---|---:|---|
| matriculas | DUPLICADO_EXACTO | Cuarentena | 496 | Se conserva la primera aparición |
| matriculas | ASIGNATURA_HUERFANA (`ZZ-A99`) | Cuarentena | 60 | Se evalúa antes de resolver conflictos: así la versión válida de una clave duplicada sobrevive |
| matriculas | PERIODO_NORMALIZADO | Normalizado | 699 | `2026 1`, `2025-II` y `2026-I` pasan a `AAAA-S` |
| matriculas | DUPLICADO_TRAS_NORMALIZACION | Cuarentena | 21 | Versiones que solo diferían en el formato del periodo |
| matriculas | DUPLICADO_CLAVE_CONFLICTO | Cuarentena | 1 | `M0031347`: gana la versión con fecha válida |
| matriculas | FECHA_MATRICULA_INVALIDA | Marcado | 148 | La fecha `2027-03-01` queda nula. El valor original se guarda en `fecha_matricula_fuente` |
| calificaciones | NOTA_FUERA_DE_RANGO | Cuarentena | 89 | Valores `-1.0`, `5.7`, `6.0`, `50.0`. No se reescalan: sería inventar el dato |
| calificaciones | NOTA_COMA_DECIMAL | Normalizado | 80 | `"3,5"` pasa a 3.5 |
| calificaciones | MATRICULA_EN_CUARENTENA | Cuarentena | 52 | Su matrícula fue rechazada (asignatura huérfana) |
| calificaciones | NOTA_FALTANTE_REVISAR | Marcado | 120 | `nota_final` vacía en matrícula Activa de un periodo cerrado. Las 120 vacías caen en este caso |
| calificaciones | APROBADA_SIN_NOTA | Marcado | 120 | `aprobada` se recalcula como `nota_final >= 3.0`. Si no hay nota, queda nula |
| estudiantes | DUPLICADO_PERSONA | Cuarentena | 60 | Mismo documento con ID `E9xxxx` y sin matrículas. Se conserva el ID que tiene matrículas |
| estudiantes | PROGRAMA_INFERIDO_DE_MATRICULAS | Inferido | 45 | Los 45 tienen todas sus matrículas en un único programa. Bandera `programa_inferido` |
| estudiantes | PERIODO_INGRESO_FUERA_DE_CATALOGO | Inferido | 1,915 | Se conservan y generan `dim_periodo.es_inferido = True` (2024-1, 2024-2, 2025-1) |
| estudiantes | FECHA_NACIMIENTO_INVALIDA | Marcado | 11 | Fecha `2031-01-01`, queda nula. Son 12 en la fuente: una pertenece a un duplicado en cuarentena |
| estudiantes | CORREO_FALTANTE | Marcado | 30 | Se conserva |

En cada ejecución se valida la conciliación: filas leídas de Bronce = Plata + Cuarentena + versiones anteriores descartadas. Si no cuadra, el pipeline se detiene.

## 5. Modelo de datos (Oro)

```
                 dim_programa ◀── dim_asignatura
                      ▲                ▲
 dim_estudiante ──────┼────────────────┼────────── dim_periodo (incluye inferidos)
   (sk_programa,      │                │                 ▲
    sk_periodo_ingreso)                │                 │
        ▲             │                │                 │
        └──── fact_matricula (id_matricula) ─────────────┤── dim_docente
        └──── fact_calificacion (id_matricula) ──────────┘
```

- **fact_matricula:** el grano es una matrícula. Incluye estado, `es_retiro_o_cancelacion`, créditos y la fecha validada.
- **fact_calificacion:** el grano es una matrícula calificada. Incluye cortes, nota, inasistencias, `aprobada` (recalculada), `estado_nota` y `puntos_ponderados` (nota × créditos).
- **Vistas DuckDB:** `vw_matricula_programa_periodo` y `vw_rendimiento_asignatura` (promedio, tasa de aprobación y reprobados por asignatura y periodo).

## 6. Seguridad y gobierno (Ley 1581 de 2012, Decreto 1377 de 2013)

- **Secretos:** se leen de `.env` (ignorado por git) o de variables de entorno. En producción irían en un gestor de secretos (Azure Key Vault o AWS Secrets Manager).
- **Seudonimización:** se usa HMAC-SHA256 con `PII_SALT` (SHA-256 con sal en una construcción con clave) para `numero_documento` → `documento_hash` e `id_estudiante` → `estudiante_key`. Cada campo usa un dominio distinto, de modo que el mismo valor no produce el mismo hash en campos diferentes.
- **Enmascaramiento:**
  - correo: `e*****@example.edu`
  - teléfono: `********29`
  - nombres y apellidos: solo iniciales (`F*** G***`)
  - fecha de nacimiento: solo año y rango de edad
- **Docentes:** el nombre se enmascara y el correo no pasa a Oro.
- **Pruebas automáticas:** verifican que `dim_estudiante` no contenga ninguna columna ni ningún valor PII en claro.
- **Mínimo privilegio (propuesta):**
  - `rol_ingesta`: escribe Bronce y Plata.
  - `rol_analitica`: solo lee Oro.
  - `rol_calidad`: lee la cuarentena.
  - Bronce y Plata contienen PII en claro, así que son zona restringida.
- **Cifrado:**
  - En tránsito: HTTPS/TLS hacia la API. El mock usa HTTP solo en local.
  - En reposo: cifrado del disco o del bucket (BitLocker, SSE-KMS), y la carpeta `data_lake` con ACL.
- **Trazabilidad:** cada fila de Bronce lleva `_run_id`, `_ingested_at` y `_source`. Además hay un manifest con hash por snapshot, logs JSON y el archivo `runs/{run_id}.json`.
- **Retención (propuesta):**
  - Bronce: 12 meses y luego archivo.
  - Cuarentena: hasta su resolución.
  - Oro: mientras exista la finalidad del tratamiento.
  - Respaldo diario del `data_lake` y de `universidad.duckdb`.

## 7. Riesgos y limitaciones

| Riesgo | Mitigación |
|---|---|
| Borrados en origen no detectados | Carga full periódica y reconciliación de claves |
| Reidentificación por combinación de atributos (cohorte, estrato, programa) | Publicar agregados con mínimo k = 5 en tableros externos |
| La sal se filtra o se pierde | Gestor de secretos y rotación planificada. Si se pierde la sal, cambian todos los seudónimos |
| Reglas de negocio supuestas (estrato 1 a 6, aprobación ≥ 3.0, cortes con igual peso) | Documentadas. Validar con Registro Académico |
| Periodos inferidos sin fechas | Bandera `es_inferido`. Solicitar el catálogo histórico |

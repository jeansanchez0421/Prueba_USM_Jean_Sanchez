# Documento de diseño: pipeline de datos académicos y reporte institucional

*Prueba técnica de Ingeniería de Datos. Datos ficticios. Versión 1.0, 2026-12-21.*

## 1. Arquitectura

```mermaid
flowchart LR
    API["API académica (mock)<br/>/auth/token · /api/v1/{recurso}<br/>token 5 min · 60 req/min · ~3 % 500"]
    EXT["extract.py<br/>token + renovación · throttle 55/min<br/>429 → Retry-After · 5xx → backoff+jitter<br/>full / incremental (watermarks)"]
    BR[("BRONCE<br/>JSONL.gz crudo + _run_id, _ingested_at, _source<br/>manifest SHA-256 (append-only)")]
    SL[("PLATA<br/>Parquet tipado y deduplicado<br/>calidad_registros · calidad_resumen")]
    QU[("CUARENTENA<br/>779 filas con motivo y JSON original")]
    GD[("ORO<br/>estrella 5 dim + 2 hechos<br/>Parquet · CSV · universidad.duckdb<br/>sin PII en claro")]
    AT["alerta_temprana.py<br/>regresión logística"]
    PBI["Power BI<br/>4 páginas + RLS"]
    OPS["run_pipeline.py (cron / Programador de tareas)<br/>logs JSON · runs/{run_id}.json · pytest"]
    API --> EXT --> BR --> SL --> GD --> PBI
    SL --> QU
    GD --> AT --> PBI
    OPS -.orquesta.-> EXT
```

La ejecución completa es `python -m src.run_pipeline --mode full|incremental`, que corre extract → bronze → silver → gold → alerta temprana → pytest y termina con un resumen de filas por capa. Una carga full tarda unos 2-3 minutos, porque el cuello de botella es el límite de la API, y reproducirla desde cero toma menos de 15 minutos (ver README).

## 2. Decisiones técnicas y justificación

| Tema | Decisión | Por qué |
|---|---|---|
| Herramientas | Python, pandas, DuckDB y Parquet; sin Spark ni base servidor | El volumen es de ~77 mil filas. DuckDB da SQL analítico en un archivo portátil que Power BI puede leer, y no requiere infraestructura. |
| Token | Se renueva 30 s antes de `expires_in`. Un 401 a mitad de la extracción provoca re-autenticación (máx. 2). Credenciales inválidas: falla sin reintentar. | Evita que el token expire en mitad de la paginación y no castiga la API con credenciales malas. |
| Límite 429 | Throttle preventivo de 55 peticiones/min en ventana deslizante. Si aun así llega un 429, se espera `Retry-After` más jitter. | Se previene en vez de reaccionar. En las pruebas de estrés hubo 3 respuestas 429 y todas se atendieron. |
| Errores 500 y de red | Hasta 6 reintentos con backoff exponencial y *equal jitter*: espera = techo/2 + U(0, techo/2), con techo = min(60, 2ⁿ) s. | El jitter evita reintentos sincronizados. Con un 15 % de errores 500 simulados, la extracción terminó completa tras 17 reintentos. |
| Paginación | `page_size=500`. Se valida que `total` no cambie entre páginas y que las filas recibidas sean igual a `total`. | Detecta extracciones incompletas, que de otro modo pasarían en silencio. |
| Incremental | Watermark = máx. `fecha_modificacion` por recurso. Avanza solo después de persistir en Bronce y nunca retrocede. | La API filtra con `>=`: las filas del borde se repiten y Plata las resuelve. |
| Idempotencia | (1) Bronce no reescribe un snapshot con el mismo SHA-256. (2) Plata se recalcula desde Bronce y conserva, por clave, el snapshot más reciente. (3) Oro y DuckDB se reconstruyen completos con reemplazo atómico. | Se verificó con full → full → incremental: el contenido de Oro quedó idéntico. |
| Bronce en JSONL | No se usa Parquet en Bronce. | La API mezcla tipos (`nota_final` llega como 3.7, `"3,5"` o `null`). JSONL conserva el valor exacto. |
| Miembros inferidos | `dim_periodo` incluye 2024-1, 2024-2 y 2025-1 con `es_inferido = True`. | El 60 % de los estudiantes ingresó en cohortes ausentes del catálogo. Descartarlos sesgaría la deserción por cohorte. |
| Claves | Claves sustitutas deterministas y miembro `-1` en cada dimensión. | Es el estándar Kimball: un hecho no se pierde por una FK faltante y la reconstrucción es reproducible. |

**Limitación conocida:** la API no expone borrados. Mitigación: una carga full periódica con reconciliación de claves.

## 3. Modelo dimensional y reglas de calidad

**Modelo estrella (Oro):**
- `fact_matricula`: grano = una matrícula, 37,872 filas.
- `fact_calificacion`: grano = una calificación por matrícula, 35,286 filas.
- Dimensiones:
  - `dim_estudiante` (3,201; seudonimizada, con `es_desertor`);
  - `dim_programa` (9);
  - `dim_asignatura` (97);
  - `dim_docente` (61; nombre enmascarado);
  - `dim_periodo` (7; 3 inferidos).
- Las cifras incluyen el miembro desconocido.
- Power BI usa las tablas de rol `dim_cohorte` y `dim_programa_estudiante` para evitar caminos ambiguos (ver `especificacion_powerbi.md`).

**Reglas de calidad (Plata).** Cada regla tiene una acción explícita: CUARENTENA, NORMALIZADO, MARCADO o INFERIDO. Todas quedan contadas en `calidad_resumen.csv`, y en cada ejecución se valida la conciliación: Bronce = Plata + Cuarentena + versiones anteriores. Desglose exacto de los **779 registros en cuarentena** (1.01 % de 77,304):

| Tabla | Motivo | Filas |
|---|---|---:|
| matriculas | DUPLICADO_EXACTO | 496 |
| matriculas | ASIGNATURA_HUERFANA (`ZZ-A99`, se evalúa antes de resolver conflictos de clave) | 60 |
| matriculas | DUPLICADO_TRAS_NORMALIZACION (solo diferían en `2026 1` / `2026-I` / `2025-II`) | 21 |
| matriculas | DUPLICADO_CLAVE_CONFLICTO (`M0031347`, se conserva la versión con fecha válida) | 1 |
| calificaciones | NOTA_FUERA_DE_RANGO (`-1.0`, `5.7`, `6.0`, `50.0`; no se reescalan) | 89 |
| calificaciones | MATRICULA_EN_CUARENTENA (su matrícula apuntaba a `ZZ-A99`) | 52 |
| estudiantes | DUPLICADO_PERSONA (mismo documento, ID `E9xxxx`, sin matrículas) | 60 |
| **Total** | | **779** |

**Correcciones que no sacan la fila de Plata:**
- **Normalizadas:** 699 periodos de matrícula, 80 notas con coma decimal.
- **Inferidas:** 45 programas de estudiante (todas sus matrículas eran de un único programa) y 1,915 cohortes fuera del catálogo.
- **Marcadas:**
  - 148 `fecha_matricula` futuras (2027-03-01), que quedan nulas y conservan el valor original;
  - 11 fechas de nacimiento futuras;
  - 30 correos vacíos.

**Notas faltantes:** las **120 notas vacías** corresponden a matrículas **Activas** de periodos cerrados (46 en 2025-2, 36 en 2026-1 y 38 en 2026-2), ninguna Retirada ni Cancelada. Se conservan con `estado_nota = NOTA_FALTANTE_REVISAR` y `aprobada = nulo`, y no entran al denominador de las tasas. La fuente traía `aprobada` en esas filas, pero no se puede verificar sin nota.

**Pruebas automáticas:** 54 pruebas pytest cubren rangos de notas, coherencia de `aprobada`, unicidad en Oro, integridad referencial, ausencia de PII, la bandera de deserción, regresión de los hallazgos del EDA el cliente HTTP simulado (token, 429, 500, 401 y paginación) y el modelo de alerta.

## 4. Seguridad y gobierno (Ley 1581 de 2012, Decreto 1377 de 2013)

- **Identificación de datos personales:** según el diccionario, son PII `numero_documento`, `nombres`, `apellidos`, `correo`, `telefono` y `fecha_nacimiento` de estudiantes, más `nombre` y `correo` de docentes.
- **Seudonimización:** HMAC-SHA256 con `PII_SALT`, una sal secreta de 16 caracteres o más leída de `.env` (es SHA-256 con sal en construcción segura).
  - `numero_documento` se convierte en `documento_hash` e `id_estudiante` en `estudiante_key`, con un dominio distinto por campo.
  - Sin la sal no es factible probar todo el espacio de cédulas. Con ella, el área autorizada puede reconciliar registros. Esto es seudonimización, no anonimización.
- **Enmascaramiento y minimización:**
  - correo: `e*****@dominio`;
  - teléfono: `********29`;
  - nombres y apellidos: solo iniciales;
  - fecha de nacimiento: año y rango de edad.
  - Las pruebas verifican que `dim_estudiante` no tenga columnas ni valores PII en claro.
- **Secretos:** `.env` está fuera del control de versiones y solo `.env.example` se versiona. En producción irían en Key Vault o Secrets Manager con rotación.
- **Roles de mínimo privilegio:**
  - `rol_ingesta`: escribe Bronce y Plata.
  - `rol_calidad`: lee la cuarentena.
  - `rol_analitica`: solo lee Oro.
  - `rol_bienestar`: ve la lista de riesgo seudonimizada y, con procedimiento formal, la re-identificación.
  - En Power BI se aplica RLS y la exportación queda deshabilitada para Analítica.
  - Bronce y Plata son zona restringida porque contienen PII.
- **Cifrado:**
  - En tránsito: TLS hacia la API; el mock usa HTTP solo en local.
  - En reposo: BitLocker o SSE-KMS en el almacenamiento del `data_lake` y del archivo `.duckdb`, con ACL por carpeta.
- **Trazabilidad y auditoría:**
  - cada fila de Bronce lleva `_run_id`, `_ingested_at` y `_source`;
  - un manifest con hash por snapshot;
  - logs JSON (`logs/pipeline.jsonl`);
  - métricas por ejecución (`runs/{run_id}.json`);
  - la cuarentena conserva el registro original y su motivo.
- **Retención y respaldo:**
  - Bronce: 12 meses y luego archivo.
  - Cuarentena: hasta su resolución con Registro Académico.
  - Oro: mientras dure la finalidad del tratamiento.
  - Respaldo diario versionado y prueba de restauración trimestral.
  - El tratamiento debe constar en la política de datos de la institución, con finalidad académica y estadística.
- **Riesgos:**

  | Riesgo | Mitigación |
  |---|---|
  | Reidentificación por combinación de atributos (cohorte + programa + estrato + rango de edad) | Publicar externamente solo agregados con k ≥ 5 |
  | Filtración de la sal | Gestor de secretos y rotación. Si se pierde la sal, cambian todos los seudónimos |
  | Uso del puntaje de riesgo para sancionar | Uso exclusivo para acompañamiento, auditado |
  | Reglas de negocio supuestas (aprobación ≥ 3.0, estrato 1 a 6) | Validarlas con Registro Académico |

## 5. Respuestas a las preguntas de negocio

**Definición de deserción.** Un estudiante es desertor si tuvo matrícula en la ventana observada (2025-2 a 2026-2) y no tiene ninguna matrícula Activa en el último periodo (2026-2). Esta definición coincide al 100 % con `estado ≠ Activo`. Resultado: **941 de 3,200 estudiantes (29.41 %)**.
- **Sesgo de observación:** la cohorte 2026-1 muestra 19.55 % frente a 30.7 %-32.6 % de las demás. La diferencia refleja menor exposición (1.8 periodos observados frente a 2.5), no menor riesgo.
- **Censura por la izquierda:** las cohortes 2024-1 a 2025-1 solo se observan desde 2025-2.
- **Continuidad entre periodos:** 17.43 % de 2025-2 a 2026-1 y 17.88 % de 2026-1 a 2026-2.

**5a. ¿Qué asignaturas concentran más reprobación y en qué periodos?**
- La reprobación institucional es **36.33 %**, y por asignatura va de 30.18 % a 42.02 %.
- Para no confundir azar con problema se usó una prueba z de proporciones. Con ese criterio, solo **P03-A03 (Arquitectura)** reprueba significativamente más (42.02 %, z = 2.24) y lo hace de forma **persistente**: supera la media en los 3 periodos (42.74 %, 41.22 % y 42.20 %).
- Entre las 15 asignaturas de los dos top 10 hay **picos puntuales** significativos en un solo periodo:
  - P06-A08: 48.12 % en 2026-1;
  - P07-A05: 45.86 % en 2026-1;
  - P08-A09: 44.68 % en 2026-1;
  - P08-A05: 44.37 % en 2026-1;
  - P04-A04: 45.16 % en 2025-2;
  - P07-A10: 45.45 % en 2025-2.
- 2026-1 concentra 4 de los 6 picos.
- El resto del top 10 está dentro de la variación aleatoria (±8.6 puntos por periodo con ~120 calificados).
- **Conclusión:** la reprobación es un fenómeno transversal, no concentrado en unas pocas asignaturas.

**5b. ¿Qué cohortes o perfiles tienen más riesgo y qué variables lo anticipan?**

Se midió el tamaño del efecto con la d de Cohen, comparando desertores y no desertores con variables del **primer periodo observado**:

| Variable | Desertores | No desertores | d de Cohen | Deserción por quintil |
|---|---:|---:|---:|---|
| Inasistencias por asignatura | 7.17 | 5.52 | 0.66 | 14.69 % (Q1) a 49.12 % (Q5) |
| Promedio de nota | 3.06 | 3.25 | -0.42 | 43.19 % (Q1) a 18.54 % (Q5) |
| % reprobadas | — | — | 0.36 | — |
| % retiros y cancelaciones | — | — | 0.12 | — |

- **Sin poder discriminante:** estrato (d = 0.00, brecha 4.8 pp, no significativa), programa (25.12 % a 32.03 %, ningún z ≥ 1.96) y edad.
- **Sin variación:** la modalidad es 100 % presencial.
- **Alerta temprana:** una regresión logística con corte1 e inasistencias obtiene AUC de prueba 0.69. En el nivel Alto, la precisión es 50 % frente al 29 % de base, con recall de 30 %. Con Alto + Medio, el recall sube al 71 %. La validación fuera de tiempo (de 2025-2 a 2026-1) da AUC 0.69.
- La nota no agrega poder predictivo sobre las inasistencias.
- Son asociaciones, no causas.

**5c. Tres acciones recomendadas y cómo medirlas**

1. **Alerta de inasistencias desde la semana 4 a 6.** Contactar desde Bienestar a los estudiantes en riesgo Alto, aproximadamente el 20 % con mayor puntaje.
   - **Medición:** piloto con asignación aleatoria por sección o programa (intervenidos frente a control).
   - **Indicador principal:** no continuidad P→P+1, hoy en 17.9 %. Meta: −3 puntos en los intervenidos, medida con diferencia en diferencias.
2. **Plan académico en P03-A03 y vigilancia de picos.** Monitorías y revisión de la evaluación en P03-A03, y un tablero que marque las asignaturas con z ≥ 1.96 en el periodo.
   - **Indicador:** reprobación de P03-A03 frente a 36.33 %, buscando z < 1.96 en dos periodos seguidos, con las demás asignaturas como grupo de comparación.
3. **Gobierno del dato académico y nuevas variables.**
   - Cierre de notas obligatorio: hoy hay 120 faltantes en matrículas activas.
   - Validación de asignaturas en origen: hoy hay 60 `ZZ-A99`.
   - Registrar asistencia por sesión y variables de financiación, que el modelo necesita.
   - **Indicadores:** % de cuarentena (de 1.01 % a menos de 0.3 %), notas faltantes al cierre = 0 y AUC del modelo al re-entrenarlo con las nuevas variables.

## 6. Declaración de uso de IA

- **Alcance:** Se utilizaron herramientas de IA generativa (Claude) como apoyo técnico durante el desarrollo para acelerar la escritura de código base (`eda_calidad.py`, `src/`, `tests/`), depurar consultas SQL/DAX y pulir la redacción de la documentación.
- **Validación y verificación:** Todas las cifras, pruebas y resultados de este documento provienen de ejecuciones reales y reproducibles del pipeline y de los scripts de análisis (`docs/resultados_analisis_negocio.md`, `docs/resultados_alerta_temprana.md`). Los hallazgos y visuales en Power BI fueron validados y ajustados manualmente.
- **Criterio y responsabilidad:** Las decisiones de arquitectura, reglas de calidad, manejo de supuestos (definición de deserción, escala de aprobación, pruebas z y d de Cohen) y el modelado final en Power BI fueron revisados, aprobados y son responsabilidad del candidato.
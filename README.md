# Pipeline de datos académicos: Bronce → Plata → Oro

Solución a la prueba técnica de Ingeniería de Datos. Todos los datos son **ficticios**.
El enunciado original está en [`docs/enunciado_prueba.md`](docs/enunciado_prueba.md).

El pipeline extrae los 7 recursos de la API simulada, los guarda crudos en **Bronce**, los limpia y valida en **Plata** (con cuarentena explícita) y construye un **modelo estrella** en **Oro** (Parquet, CSV y DuckDB) listo para Power BI.

## 1. Reproducir en menos de 15 minutos

Requisitos: Python 3.9 o superior. Docker es opcional.

```bash
# 1) Entorno
python -m venv .venv
.venv\Scripts\activate            # Windows
# source .venv/bin/activate       # Linux / macOS
pip install -r requirements.txt

# 2) Configuración (no se versiona)
copy .env.example .env            # Windows   |   cp .env.example .env  (Linux/macOS)
#   Completa CLIENT_ID, CLIENT_SECRET (las del enunciado) y PII_SALT:
python -c "import secrets; print(secrets.token_urlsafe(32))"

# 3) API simulada (en otra terminal)
python mock_api/server.py         # o: docker compose up --build

# 4) Pipeline completo + pruebas
python -m src.run_pipeline --mode full

# 5) Carga incremental (solo trae lo modificado desde el último watermark)
python -m src.run_pipeline --mode incremental

# Otros
python -m src.run_pipeline --skip-extract   # reconstruye Plata/Oro desde Bronce, sin llamar la API
python -m src.extract --mode full           # solo extracción a Bronce
python -m pytest -q                         # pruebas
python eda_calidad.py                       # auditoría exploratoria de los CSV (solo lectura)
python -m src.analisis_negocio              # preguntas de negocio sobre Oro -> docs/resultados_analisis_negocio.md
python -m src.alerta_temprana               # alerta temprana -> data_lake/gold/alerta_temprana_estudiantes.csv
```

La carga completa tarda entre 2 y 3 minutos, porque el cliente se limita a 55 peticiones por minuto para no superar el límite de la API (60/min). Al final se imprime un resumen con las filas por capa, el resultado de pytest y los comandos para reproducir.

## 2. Estructura

```
├── .env.example            Variables requeridas (sin valores secretos)
├── requirements.txt
├── eda_calidad.py          Auditoría exploratoria (paso previo al pipeline)
├── mock_api/               API simulada del enunciado
├── data/                   CSV/JSON de referencia (la entrega extrae vía API)
├── docs/
│   ├── arquitectura.md     Diseño, decisiones, modelo de datos, calidad, seguridad, riesgos
│   ├── documento_diseno.md            Documento de diseño (máx. 4 páginas)
│   ├── especificacion_powerbi.md      Modelo, relaciones, medidas DAX y páginas del reporte
│   ├── resultados_analisis_negocio.md Salida de analisis_negocio.py
│   ├── resultados_alerta_temprana.md  Métricas y límites del modelo de alerta
│   ├── diccionario_de_datos.md
│   └── enunciado_prueba.md
├── src/
│   ├── config.py           Configuración, rutas, logging JSON
│   ├── extract.py          Cliente HTTP robusto + watermarks
│   ├── bronze.py           Persistencia cruda + manifest + idempotencia
│   ├── silver.py           Limpieza, tipado, reglas de calidad, cuarentena
│   ├── security.py         Seudonimización y enmascaramiento (Ley 1581/2012)
│   ├── gold.py             Modelo estrella (Parquet, CSV, DuckDB)
│   ├── run_pipeline.py     Orquestador CLI
│   ├── analisis_negocio.py Deserción, preguntas 5a/5b y calidad (DuckDB, solo lectura)
│   └── alerta_temprana.py  Prototipo de alerta temprana (regresión logística interpretable)
├── tests/
│   ├── test_calidad.py     Rangos, duplicados, integridad, PII, regresión EDA
│   ├── test_extract.py     Token, 429, backoff, 401, paginación (sin red)
│   └── test_alerta.py      AUC, regresión logística, split y métricas
├── data_lake/              (generado, ignorado por git)
│   ├── bronze/{recurso}/ingest_date=AAAA-MM-DD/{run_id}.jsonl.gz + _manifest.json
│   ├── silver/{tabla}.parquet, cuarentena_{tabla}.parquet, calidad_registros.parquet, calidad_resumen.csv
│   ├── gold/{tabla}.parquet|.csv, universidad.duckdb
│   ├── state/watermarks.json
│   └── runs/{run_id}.json  Métricas de cada ejecución
└── logs/pipeline.jsonl     (generado) Logs estructurados en JSON
```

## 3. Resultado de referencia (ejecución full del 2026-12-21)

| Recurso | Bronce | Plata | Cuarentena |
|---|---:|---:|---:|
| programas | 8 | 8 | 0 |
| periodos | 3 | 3 | 0 |
| docentes | 60 | 60 | 0 |
| asignaturas | 96 | 96 | 0 |
| estudiantes | 3,260 | 3,200 | 60 |
| matriculas | 38,450 | 37,872 | 578 |
| calificaciones | 35,427 | 35,286 | 141 |

Oro: `dim_programa` 9, `dim_periodo` 7 (3 inferidos), `dim_asignatura` 97, `dim_docente` 61, `dim_estudiante` 3,201, `fact_matricula` 37,872 y `fact_calificacion` 35,286. Cada dimensión incluye el miembro desconocido `-1`. Además, `alerta_temprana_estudiantes` tiene 3,200 filas. Pruebas: 54 de 54 pasaron.

Verificaciones realizadas:
- **Idempotencia:** dos cargas full seguidas y luego una incremental dejan Bronce sin duplicar (los snapshots idénticos no se reescriben) y el contenido de cada tabla de Oro es idéntico (mismo hash antes y después).
- **Robustez:** se probó contra una instancia de la API con token de 40 s, límite de 40 peticiones por minuto y 15 % de errores 500. El cliente completó 38,450 matrículas con 17 reintentos, 3 respuestas 429 atendidas y 3 renovaciones de token.

## 4. Configuración

| Variable | Obligatoria | Descripción |
|---|---|---|
| `API_BASE_URL` | no (`http://localhost:8000`) | URL de la API |
| `CLIENT_ID` / `CLIENT_SECRET` | sí | Credenciales del cliente. Nunca van en el código. |
| `PII_SALT` | sí (16 caracteres o más) | Sal secreta para la seudonimización HMAC-SHA256 |
| `FECHA_REFERENCIA` | no (hoy) | Fija la fecha "hoy" de las reglas, para que los resultados sean reproducibles |
| `DATA_LAKE_DIR`, `LOG_DIR` | no | Rutas de salida |
| `CLIENT_RATE_LIMIT_PER_MIN` | no (55) | Límite preventivo de peticiones del cliente |

## 5. Orquestación

`src/run_pipeline.py` ejecuta los pasos en orden (extract → bronze → silver → gold → alerta temprana → pytest) y se detiene ante cualquier error de extracción, configuración o conciliación. Termina con código distinto de 0 si fallan las pruebas. Programación sugerida:

```
# cron (Linux), todos los días a las 2:00 a. m.
0 2 * * * cd /ruta/proyecto && .venv/bin/python -m src.run_pipeline --mode incremental >> logs/cron.log 2>&1
# Windows: Programador de tareas con la acción
#   .venv\Scripts\python.exe -m src.run_pipeline --mode incremental   (Iniciar en: carpeta del proyecto)
```

Para producción se recomienda migrar a Prefect o Airflow, donde cada función `construir_*` sería una tarea. Ver `docs/arquitectura.md`.

## 6. Uso de IA

Se utilizaron herramientas de IA (Claude) como apoyo para acelerar el desarrollo del código base, depurar fórmulas en Power BI/DAX y revisar la redacción técnica. Todas las decisiones de diseño, reglas de calidad y resultados fueron ejecutados, validados y ajustados manualmente.

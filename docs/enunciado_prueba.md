# Prueba técnica – Ingeniero/a de Datos

Todos los datos de este paquete son **ficticios**. No necesitas ni recibirás acceso a ninguna plataforma institucional.

## Escenario
Una universidad usa un sistema académico (tipo Q10) y quiere un flujo de datos confiable para reportar matrícula, rendimiento y deserción. Tú diseñas e implementas ese flujo sobre una **API simulada** que se comporta como un sistema real: el token expira, hay paginación, límite de peticiones y fallos intermitentes.

## Cómo levantar la API
Con Docker:
```
docker compose up --build
```
Sin Docker (Python 3.9+, sin dependencias):
```
python mock_api/server.py        # http://localhost:8000
```
- Autenticación: `POST /auth/token` con JSON `{"client_id":"candidato","client_secret":"secreto-ficticio-123"}`.
- Datos: `GET /api/v1/{recurso}?page=1&page_size=200&modificado_desde=2026-03-01T00:00:00` con cabecera `Authorization: Bearer <token>`.
- Recursos: `programas, periodos, asignaturas, docentes, estudiantes, matriculas, calificaciones`.
- Comportamiento: el token expira a los 5 min; máx. 60 peticiones/min por token (429 con `Retry-After`); ~3 % de respuestas 500 aleatorias.
- Los mismos datos están en `data/*.csv` y `data/*.json` por si quieres inspeccionarlos (la **entrega debe extraer vía API**).

Credenciales reales o secretos **no deben quedar escritos en tu código ni en el repositorio**.

## Qué debes entregar (plazo: 5 días calendario; esfuerzo estimado 6–8 h)
1. **Repositorio** (Git o ZIP) con el código y un `README` que permita reproducir todo en menos de 15 minutos.
2. **Documento de diseño** (máx. 4 páginas) con: diagrama de arquitectura, decisiones y justificación de herramientas, modelo de datos, reglas de calidad, seguridad y riesgos.
3. **Reporte** (Power BI `.pbix` preferible; o dashboard web / PDF) sobre la capa final.
4. **Respuestas a las 3 preguntas de negocio** (sección 5) con evidencia.

## Retos
**1. Extracción.** Cliente que se autentique y renueve el token, pagine, reintente con backoff, respete el 429, soporte carga completa e incremental y sea idempotente (ejecutarlo dos veces no duplica). Logs estructurados.

**2. Pipeline por capas.** Bronce (crudo + metadatos de carga) → Plata (limpio, tipado, deduplicado, con reglas de calidad y cuarentena de rechazados) → Oro (modelo dimensional: `dim_estudiante`, `dim_programa`, `dim_asignatura`, `dim_periodo`, `fact_matricula`, `fact_calificacion`). Incluye pruebas de calidad y orquestación (Airflow, Prefect, cron documentado u otro).

**3. Seguridad y gobierno.** Gestión de secretos; identificación y protección de datos personales (Ley 1581 de 2012 y Decreto 1377 de 2013): seudonimización/enmascaramiento en la capa de análisis; roles de mínimo privilegio; cifrado en tránsito y en reposo; trazabilidad y auditoría; retención y respaldo; análisis breve de riesgos.

**4. Reportería.** Matrícula por programa y periodo; rendimiento (promedio y tasa de aprobación por asignatura y programa); indicador de deserción por cohorte con definición explícita; página de calidad de datos.

**5. Preguntas de negocio.**
 a. ¿Qué asignaturas concentran mayor reprobación y en qué periodos?
 b. ¿Qué cohortes o perfiles tienen mayor riesgo de deserción y qué variables lo anticipan?
 c. ¿Qué tres acciones recomendarías a la dirección académica y cómo medirías su efecto?
 (Opcional: propuesta sencilla de alerta temprana, con sus límites.)

## Reglas
- Puedes usar IA y documentación; **debes declararlo** y poder explicar cada decisión en la sustentación (30–40 min).
- Los datos pueden traer problemas: detéctalos, documenta cómo los trataste y por qué. No los "arregles" en silencio.
- No uses datos reales de ninguna institución.
- Evaluamos: robustez, diseño, seguridad, utilidad del reporte, honestidad analítica y claridad.

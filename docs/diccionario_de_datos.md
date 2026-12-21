# Diccionario de datos (datos ficticios)

Estructura inspirada en sistemas académicos; no corresponde a ninguna base de datos real.

| Recurso | Clave | Campos |
|---|---|---|
| programas | id_programa | nombre, nivel, modalidad, fecha_modificacion |
| periodos | id_periodo | fecha_inicio, fecha_fin, fecha_modificacion |
| asignaturas | id_asignatura | id_programa, nombre, creditos, semestre, fecha_modificacion |
| docentes | id_docente | nombre, correo, vinculacion (Planta/Cátedra/Ocasional), fecha_modificacion |
| estudiantes | id_estudiante | tipo_documento, numero_documento, nombres, apellidos, correo, telefono, fecha_nacimiento, estrato, id_programa, periodo_ingreso, estado, fecha_modificacion |
| matriculas | id_matricula | id_estudiante, id_asignatura, id_docente, periodo, estado (Activa/Retirada/Cancelada), fecha_matricula, fecha_modificacion |
| calificaciones | id_matricula | corte1, corte2, corte3, nota_final, inasistencias, aprobada, fecha_modificacion |

Notas
- Escala de notas esperada: 0.0 a 5.0; aprobación con 3.0 o más.
- `estado` del estudiante: Activo, Inactivo, Pérdida de calidad de estudiante.
- `fecha_modificacion` (ISO 8601, hora local) sirve para cargas incrementales.
- Campos con datos personales (para el reto de seguridad): numero_documento, nombres, apellidos, correo, telefono, fecha_nacimiento.
- La calidad de los datos **no está garantizada**.

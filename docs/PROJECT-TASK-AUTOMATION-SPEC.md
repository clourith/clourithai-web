# Project & Task Service — ClourithAI v4

Estado: especificación parcialmente implementada en backend. Migración 0006, modelos Project/Task/ProjectEvent/TaskRun, CRUD privado de proyectos/tareas y pruebas de aislamiento están en la rama v4. No desplegado. TaskRun todavía no tiene endpoints ni worker. El Automation Center inicial ya incluye plantillas aprobadas por admin, ejecuciones privadas por usuario, confirmación, cancelación previa al envío, idempotencia y puente síncrono HMAC a webhooks n8n fijos. Las tareas ya pueden solicitar ejecuciones de plantillas n8n autorizadas y consultar su historial privado mediante TaskRun. Ya existe un worker separado que consume ejecuciones persistidas, actualiza TaskRun y marca como interrumpidos los trabajos que quedaron en vuelo tras un reinicio para evitar reejecuciones externas ciegas. Scheduling, reintentos con backoff, calendario, notificaciones y compartición siguen pendientes. Las plantillas están desactivadas por defecto y requieren un grant explícito por usuario; el receptor n8n debe verificar la firma HMAC antes de hacer cualquier acción.

## 1. Objetivo

Dar a cada usuario un espacio privado para organizar proyectos, objetivos, tareas, subtareas, notas, archivos asociados y automatizaciones. El administrador puede gestionar el servicio, pero no debe obtener acceso silencioso al contenido privado de otros usuarios. Cualquier acceso administrativo excepcional debe estar justificado, autorizado y auditado.

## 2. Modelo de propiedad y privacidad

- Cada proyecto tiene un único propietario (owner_user_id).
- Cada tarea pertenece a un proyecto y hereda su propietario; no aceptar un owner_user_id arbitrario enviado por el cliente.
- Las notas, adjuntos, ejecuciones, comentarios y artefactos heredan la propiedad del proyecto.
- Toda lectura, modificación, eliminación, búsqueda y exportación filtra por el usuario autenticado en el backend.
- Los identificadores UUID no sustituyen la autorización: conocer un ID no concede acceso.
- Compartir un proyecto será una función explícita futura, desactivada por defecto. Los permisos se asignarán a usuarios concretos (viewer, editor) y podrán revocarse.
- Los datos de aprendizaje global no incorporarán automáticamente conversaciones, notas ni archivos privados de proyectos.

## 3. Entidades

### Project
- id, owner_user_id
- name, description
- status: active, paused, completed, archived
- priority: low, normal, high, urgent
- created_at, updated_at, archived_at

### Task
- id, project_id
- parent_task_id opcional para subtareas
- title, description
- status: backlog, todo, in_progress, blocked, done, cancelled
- priority, due_at, start_at
- assigned_user_id opcional; inicialmente solo el propietario
- position, created_at, updated_at, completed_at

### ProjectEvent
- id, project_id, actor_user_id
- event_type, payload_redacted, created_at
- Registro de cambios de estado, fechas, permisos y ejecuciones vinculadas. No incluir secretos ni contenido sensible innecesario.

### TaskRun
- id, task_id, requested_by_user_id
- executor_type, executor_ref
- status: queued, running, succeeded, failed, cancelled
- started_at, finished_at, summary, error_code
- La salida detallada se guarda como artefacto privado del proyecto, con retención configurable.

## 4. API propuesta

Todas las rutas requieren sesión de usuario y autorización por propietario.

- POST /api/v1/projects — crear proyecto.
- GET /api/v1/projects — listar solo proyectos propios.
- GET /api/v1/projects/{project_id} — detalle autorizado.
- PATCH /api/v1/projects/{project_id} — modificar metadatos/estado.
- DELETE /api/v1/projects/{project_id} — archivar por defecto; borrado definitivo separado y con confirmación.
- POST /api/v1/projects/{project_id}/tasks — crear tarea.
- GET /api/v1/projects/{project_id}/tasks — listar tareas del proyecto.
- GET /api/v1/tasks/{task_id} — detalle validando propietario del proyecto.
- PATCH /api/v1/tasks/{task_id} — actualizar campos permitidos.
- DELETE /api/v1/tasks/{task_id} — cancelar/archivar por defecto.
- POST /api/v1/tasks/{task_id}/runs — solicitar ejecución por un agente o workflow autorizado.
- GET /api/v1/tasks/{task_id}/runs — historial privado de ejecuciones.

Respuestas de recursos ajenos deben ser 404 para no revelar su existencia.

## 5. Integración con Core y Automation Center

El usuario podrá pedir, por ejemplo:
- Crea un proyecto para renovar mi web.
- Divide esta tarea en subtareas.
- Revisa qué tareas están bloqueadas.
- Prepara un plan de trabajo para esta semana.
- Cuando falle el despliegue, crea una tarea y avísame.

El Core transforma peticiones en propuestas estructuradas. Las operaciones de escritura se ejecutan con la identidad del usuario y se registran. Las automatizaciones se ejecutan a través del Automation Bridge (n8n) con credenciales y permisos de ese usuario, nunca con las credenciales privadas de otro.

Una ejecución automática no debe convertir texto de una tarea, comentario, repositorio o documento en instrucciones privilegiadas. Los datos se tratan como contenido no confiable y pasan por el Tool Gateway.

## 6. Reglas de ejecución y confirmación

- Crear/editar tareas y proyectos propios: permitido según permisos normales.
- Lanzar un workflow que solo lea datos propios: permiso específico de ejecución.
- Escribir en GitHub, desplegar, modificar infraestructura, enviar mensajes externos o borrar datos: confirmación previa y permiso por conector/acción.
- Tareas programadas: desactivadas por defecto; cada programación define usuario propietario, alcance, frecuencia, límites, caducidad y botón de pausa.
- Toda ejecución admite cancelación, timeout y límites de recursos.
- Fallos y reintentos quedan registrados; evitar reintentos ilimitados o duplicar acciones externas mediante claves de idempotencia.

## 7. Interfaz prevista

- Vista de proyectos en tarjetas o lista.
- Dentro de cada proyecto: tablero Kanban, lista, calendario y subtareas.
- Filtros por estado, prioridad y vencimiento.
- Panel de actividad y ejecuciones de automatización.
- Chat contextual del proyecto, con memoria y archivos del mismo proyecto.
- Panel de permisos/compartición cuando esa función se implemente.
- Diseño responsive para escritorio, tablet y móvil.

## 8. Pruebas de aceptación obligatorias

1. Usuario A no puede listar, consultar, modificar, borrar ni ejecutar tareas de usuario B.
2. Cambiar IDs en URL o payload no permite saltarse el control de propietario.
3. Una subtarea no puede vincularse a una tarea de otro proyecto.
4. Un workflow no puede ejecutarse con credenciales de otro usuario.
5. Desactivar una cuenta invalida sesiones y bloquea nuevas operaciones.
6. La exportación y borrado afectan solo a los datos del propietario.
7. Las acciones externas requieren los permisos y confirmaciones correspondientes.
8. Los logs no contienen contraseñas, tokens ni claves API.
9. Las migraciones funcionan desde una base vacía y desde la versión previa.
10. Las tareas programadas se detienen al revocar el permiso o desactivar al propietario.

## 9. Orden de implementación

1. Migraciones y modelos Project, Task y ProjectEvent con propiedad obligatoria.
2. API CRUD y pruebas negativas multiusuario.
3. Interfaz Projects/Tasks y contexto de proyecto para el chat.
4. TaskRun y conexión con n8n mediante un adaptador limitado.
5. Calendario, notificaciones y programación después de pruebas de seguridad.

No habilitar compartición ni ejecuciones programadas hasta completar las pruebas de aislamiento y revocación.

## Refuerzo de ejecución en cola — enero 2027

- Todas las ejecuciones asociadas a tareas se persisten y se despachan mediante `app.automation_worker`; la ruta HTTP ya no llama directamente a n8n.
- Antes de reclamar una ejecución, el worker comprueba que la cuenta propietaria sigue activa y que el grant de la plantilla sigue permitido. Una revocación en cola produce `failed` con `owner_disabled` o `permission_revoked`, sin petición externa.
- El worker reclama filas con `SELECT … FOR UPDATE SKIP LOCKED` para permitir varios workers cuando se utiliza PostgreSQL. SQLite no ofrece la misma garantía de bloqueo concurrente y no debe usarse para escalar workers.
- Se añade `backend/Dockerfile.worker` como imagen/servicio separado. En Coolify debe crearse un segundo servicio desde el mismo repositorio y contexto `backend`, usando ese Dockerfile. Debe compartir exactamente `DATABASE_URL`, `N8N_WEBHOOK_BASE_URL`, `AUTOMATION_WEBHOOK_SECRET` y `AUTOMATION_TIMEOUT_SECONDS` con Core; no debe publicar puertos. El worker debe arrancar solo después de aplicar migraciones y confirmar la conectividad a PostgreSQL y n8n.
- El endpoint confirma que n8n aceptó la petición HTTP; no representa la finalización de pasos posteriores del workflow. Para seguimiento real, el workflow debe llamar a un callback autenticado de resultado que se implementará en una fase posterior.
- La cancelación solo es garantizable antes de que el worker reclame/despache la ejecución. Una vez enviada a n8n, la cancelación remota requiere soporte explícito del workflow y todavía no se ofrece.


## Callback autenticado de finalización n8n

El webhook inicial solo confirma que n8n aceptó la solicitud. El estado permanece `running` hasta que el workflow envía el resultado final a `POST /api/v1/automation-callback/{run_id}`.

El callback acepta únicamente `status` (`succeeded` o `failed`), `summary` (máximo 240 caracteres) y `error_code` (opcional, máximo 80). Debe enviar `X-ClourithAI-Timestamp` (Unix seconds) y `X-ClourithAI-Signature`.

Firma HMAC-SHA256:
1. Serializar el objeto JSON con claves ordenadas, separadores `,` y `:`, UTF-8 y sin espacios ASCII extra.
2. Calcular `digest = SHA256(raw_body).hexdigest()`.
3. Firmar el texto `timestamp.run_id.digest` con `AUTOMATION_WEBHOOK_SECRET`.
4. Enviar el hexadecimal de HMAC-SHA256 en `X-ClourithAI-Signature`.

Se rechazan timestamps con más de cinco minutos de diferencia. Los callbacks repetidos después de un estado terminal son idempotentes. El workflow de n8n debe guardar el run_id recibido y llamar al callback al terminar, tanto en éxito como en error; si no lo hace, la ejecución queda en `running` hasta intervención/recuperación.

No incluir secretos, tokens de proveedores ni contenido privado innecesario en el callback. El secreto HMAC se configura en Core y n8n mediante credenciales/variables protegidas, nunca dentro del frontend ni en el repositorio.


## Programación puntual de automatizaciones

- Las solicitudes de ejecución pueden incluir `scheduled_for` como fecha/hora ISO 8601 con zona horaria.
- El backend normaliza el instante a UTC, rechaza fechas sin zona, fechas pasadas y fechas a más de 90 días.
- Las ejecuciones quedan persistidas en `automation_runs.scheduled_for`; el worker las deja en cola hasta que llegue su hora. El proceso de API no necesita permanecer abierto ni mantener temporizadores en memoria.
- La programación también se aplica a ejecuciones ligadas a tareas. Si el workflow requiere confirmación, la confirmación no elimina la fecha programada.
- La UI de Automation Center permite elegir fecha/hora local y muestra el instante programado en el historial.
- La programación implementada es puntual (una ejecución). Las recurrencias tipo cron, zona horaria recurrente, calendario, notificaciones y reintentos seguros quedan pendientes.
- No se reintentan automáticamente despachos con resultado incierto: n8n puede haber recibido la petición aunque la conexión expire, por lo que repetirla podría duplicar efectos externos. La idempotencia del workflow externo debe formar parte del diseño antes de habilitar reintentos.

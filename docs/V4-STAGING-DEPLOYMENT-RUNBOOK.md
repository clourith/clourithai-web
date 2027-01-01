# ClourithAI v4 — Runbook de despliegue en staging

> Este procedimiento es para una instancia de staging aislada. No debe apuntarse a la base de datos, volúmenes ni dominios de producción.

## 1. Separación de entornos

- Crear un proyecto/stack independiente en Coolify para v4.
- Usar una base de datos exclusiva de staging y un volumen de archivos exclusivo.
- Mantener `main`, el frontend actual, el webhook v3 y los servicios productivos sin cambios.
- Usar un dominio de staging distinto y restringirlo mientras se valida.
- No reutilizar claves de sesión, pepper, cifrado ni callback de producción.

## 1.1 Integración de consulta con Coolify (solo lectura)

La integración de ClourithAI con Coolify comienza en modo estrictamente **read-only**. No habilitar permisos de despliegue, escritura, eliminación ni acceso a valores sensibles.

1. En la instancia de Coolify, habilitar el acceso a la API desde Settings → Advanced.
2. Crear un API token para el equipo/proyecto de staging con permiso `read` y alcance limitado a las aplicaciones, servicios y despliegues necesarios. Usar una caducidad corta (por ejemplo, 30 días).
3. Guardar el token exclusivamente como secreto de entorno `COOLIFY_API_TOKEN` del servicio `core` en el stack v4 de staging. No introducirlo en Git, tickets, logs ni conversaciones.
4. Mantener `COOLIFY_BASE_URL=http://coolify:8080/api/v1`. El contenedor `core` debe estar conectado a la red Docker externa `coolify` y poder resolver el nombre interno `coolify`.
5. Si Coolify tiene una lista de IP permitidas para la API, permitir únicamente el origen de red que corresponda al backend de staging.
6. Con una sesión de administrador de ClourithAI, consultar `GET /api/v1/admin/coolify/status`. La respuesta debe indicar `connected=true`, `configured=true` y `mode=read-only`.
7. Si el estado indica `api_token_not_configured`, comprobar que el secreto está asignado al servicio `core` y que el contenedor se ha recreado con la variable disponible. No mostrar el valor del token para diagnosticarlo.

Los endpoints de consulta de aplicaciones, servicios y despliegues deben seguir filtrando campos sensibles. Las acciones de inicio, parada, reinicio, redespliegue o eliminación permanecen deshabilitadas; una propuesta registrada no equivale a una ejecución. Cualquier futura capacidad de escritura requiere una revisión de seguridad independiente y aprobación explícita del administrador.

## 2. Servicios

### Core API

- Construir desde la rama `v4-architecture`.
- Mantener el contenedor sin privilegios y sin publicar directamente el puerto de base de datos.
- Health check: `/healthz`.
- Readiness: `/readyz` (requiere DB y Ollama accesibles).
- Ejecutar `alembic upgrade head` como paso controlado antes de iniciar la nueva versión. El head esperado de esta rama es `0022_integration_operations`; verificarlo siempre con `alembic heads` en la imagen exacta que se vaya a probar.
- Configurar el volumen persistente en `/data/clourithai/files`, con escritura para UID 10001 (`appuser`). El contenedor también necesita acceso a la carpeta de datos indicada para los modelos de embedding.
- No montar el socket Docker ni el filesystem completo del host.

**Réplicas de Core API:** ejecutar inicialmente una sola réplica. El coordinador de descargas de modelos usa actualmente un bloqueo y tareas en memoria del proceso; no es seguro escalar Core API horizontalmente ni permitir que dos procesos gestionen pulls simultáneos. Además, la recuperación de jobs activos se debe ejecutar desde un único proceso. No aumentar réplicas hasta implementar y probar coordinación distribuida de pulls (bloqueo transaccional/advisory en PostgreSQL y worker de descargas dedicado), recuperación con lease y pruebas de concurrencia multiinstancia.

### Automation Worker

- Construir con `backend/Dockerfile.worker`.
- Ejecutar el comando de worker definido en el Dockerfile.
- No asignar dominio público ni puerto entrante.
- Conectar únicamente a la misma DB de staging, al Core/API interno cuando sea necesario y al webhook interno de n8n.
- Escalar inicialmente a una sola réplica. Para varias réplicas, utilizar PostgreSQL y verificar el bloqueo `SKIP LOCKED`.

### Local Voice Worker

- Construir con `backend/Dockerfile.voice`.
- No asignar dominio público ni puerto entrante. El Core debe ser el único cliente.
- Configurar `VOICE_WORKER_SECRET` con el mismo secreto aleatorio en Core y worker.
- Configurar `VOICE_MODEL_SIZE=tiny`, `VOICE_DEVICE=cpu`, `VOICE_COMPUTE_TYPE=int8` inicialmente.
- Montar un volumen persistente privado en `/models`, escribible por UID 10002 (`voiceuser`). Configurar `VOICE_MODEL_PATH=/models/tiny` o la ruta local equivalente que contenga el modelo CTranslate2 completo.
- **No se descarga ningún modelo cuando un usuario pulsa el micrófono.** El worker solo carga un directorio local que ya haya sido provisionado; si falta, `/healthz` devuelve `model_installed=false` y la API informa `model_not_installed`.
- La provisión y actualización del modelo es una tarea administrativa fuera de las rutas de usuario: obtener una distribución CTranslate2 de una fuente de confianza en un proceso controlado, verificar su integridad/licencia, copiarla al volumen privado y asignar propiedad/permisos a UID 10002. No montar el socket Docker ni exponer el volumen a usuarios. No guardar tokens de descarga en el contenedor ni en Git.
- Antes de activar el dictado, verificar desde el worker que la ruta configurada existe y contiene al menos el archivo `model.bin` de CTranslate2; `/healthz` solo informa `model_installed=true` cuando se cumple esa condición. Después ejecutar una transcripción de prueba autorizada en staging.
- El audio se procesa en el worker, se elimina el fichero temporal al terminar y no se conserva como archivo del usuario.

### n8n

- Utilizar una instancia/workflows de staging.
- Cada workflow autorizado debe validar la firma HMAC de la petición entrante y aplicar una clave de idempotencia antes de realizar efectos externos.
- Al final del workflow, enviar el callback firmado de estado a Core.
- No considerar la respuesta HTTP 2xx inicial como ejecución completada.

## 3. Variables de entorno

Configurar en el gestor de secretos de Coolify; nunca guardarlas en Git:

- `ENVIRONMENT=production` para el comportamiento de autenticación de la instancia de staging.
- `DATABASE_URL` con credenciales exclusivas de staging.
- `OLLAMA_BASE_URL` apuntando al servicio Ollama interno.
- `OLLAMA_MODEL` con un modelo realmente instalado.
- `BOOTSTRAP_ADMIN_USERNAME` y `ADMIN_PASSWORD_HASH` para el primer administrador.
- `AUTH_PEPPER` con un secreto aleatorio largo.
- `CREDENTIALS_ENCRYPTION_KEY` con clave de cifrado compatible con la implementación actual.
- `N8N_WEBHOOK_BASE_URL` y `AUTOMATION_WEBHOOK_SECRET` (mínimo 32 caracteres aleatorios).
- `AUTOMATION_TIMEOUT_SECONDS` y `AUTOMATION_WORKER_POLL_SECONDS`.
- `FILE_STORAGE_PATH=/data/clourithai/files`.
- `MAX_UPLOAD_BYTES` y `MAX_USER_STORAGE_BYTES`.
- Core: `VOICE_WORKER_URL=http://voice-worker:8090`, `VOICE_WORKER_SECRET` (mínimo 32 caracteres aleatorios) y `VOICE_MAX_AUDIO_BYTES`.
- Voice worker: el mismo `VOICE_WORKER_SECRET`, `VOICE_MODEL_SIZE=tiny`, `VOICE_DEVICE=cpu`, `VOICE_COMPUTE_TYPE=int8`, `VOICE_MODEL_DIR=/models`, `VOICE_MODEL_PATH=/models/tiny` y `VOICE_CPU_THREADS`.

El Core y el worker deben compartir los valores de DB y bridge. Los secretos no deben aparecer en logs ni variables del frontend.

## 4. Validaciones obligatorias

1. Ejecutar migraciones y confirmar que Alembic queda en `0022_integration_operations` (o en el head real mostrado por `alembic heads` para el commit probado).
2. Verificar `/healthz` y `/readyz`.
3. Crear el primer administrador y probar login/logout, CSRF y revocación de sesión.
4. Crear dos usuarios de prueba y verificar aislamiento de conversaciones, memorias, archivos, proyectos, integraciones y notificaciones.
5. Confirmar que usuarios normales no pueden gestionar modelos, instalar agentes ni acceder a endpoints de administración.
6. Conectar un token GitHub de staging, probar lectura de repositorios y crear rama, commit de archivo y pull request de prueba con confirmación; comprobar que el token nunca aparece en respuestas/logs.
7. En Agent Hub, fijar un commit de repositorio de prueba, generar SBOM CycloneDX y consultar OSV; verificar que se informa cuando la consulta no está disponible y que no se ejecuta ningún script.
8. Probar una descarga de modelo con preflight y confirmar que el modelo de respaldo está protegido.
9. Subir, descargar y borrar archivos; redeplegar Core y comprobar que el volumen conserva los ficheros.
10. Generar PDF, DOCX y XLSX desde el chat y descargar los artefactos.
11. Crear un proyecto, crear/editar archivos de workspace, exportar ZIP, importar un ZIP válido y comprobar rechazo de traversal, symlinks, archivos secretos, binarios y límites; verificar que HTML preview no ejecuta scripts ni realiza conexiones externas.
12. Ejecutar un workflow n8n de staging: queued → running → callback succeeded/failed; probar firma inválida, callback caducado, idempotencia y revocación de permisos.
13. Programar una ejecución futura y una recurrente, reiniciar el worker y confirmar que no se despacha antes de tiempo y se recupera sin ráfagas.
14. Probar dictado con micrófono real, comprobar transcripción CPU local y eliminación del temporal. Confirmar previamente que el modelo fue provisionado por el administrador y que el endpoint de estado informa `available=true`.
15. Confirmar notificaciones privadas y el registro de auditoría administrativo.
16. Ejecutar pruebas de backup y restauración en un entorno desechable.
17. Probar los modos de colaboración directo, doble revisión, Consejo y Planificador con tres modelos locales distintos; revisar permisos y límites de recursos.
18. Revisar logs, recursos y límites de memoria con varios usuarios y modelos.

## 5. Criterios para promover a producción

No promover hasta que:
- Todas las pruebas CI del commit exacto estén en verde.
- El smoke test end-to-end en staging esté documentado.
- Backup y restore estén probados.
- Los volúmenes persistentes y permisos estén verificados.
- Las credenciales y secretos estén fuera del repositorio.
- Los límites del VPS hayan sido medidos bajo carga real.
- Exista un plan de rollback de imagen, DB y archivos.

La aprobación para desplegar en producción es una acción separada. Este runbook no ejecuta despliegues ni migraciones por sí mismo.

## 6. Backup y restauración

Se incluyen `ops/backup.sh` y `ops/restore.sh` para PostgreSQL y el volumen privado de archivos.

### Backup

Configurar en el host, sin guardar secretos en Git:
- `DB_CONTAINER`: nombre del contenedor PostgreSQL.
- `DB_USER` y `DB_NAME`.
- `FILES_PATH`: ruta host del volumen persistente de archivos.
- `BACKUP_DIR`: destino, por defecto `/var/backups/clourithai`.
- `BACKUP_QUIESCED=true`: confirmación explícita de que Core API, workers y cualquier proceso que escriba en DB/volumen están detenidos o en mantenimiento. Sin esta variable el script se niega a continuar.
- Preferido: `AGE_RECIPIENT` con una clave pública age. Si se omite, el script se niega a crear copias sin cifrar salvo que se establezca expresamente `ALLOW_UNENCRYPTED_BACKUP=true`.

Detener primero Core API y todos los workers/procesos que escriban en PostgreSQL o en el volumen de archivos; verificar que no quedan escritores y ejecutar `BACKUP_QUIESCED=true bash ops/backup.sh` (junto con las demás variables). Esta pausa evita capturar metadatos y archivos en instantes distintos. El script genera dump PostgreSQL, archivo comprimido de documentos, manifiesto y SHA-256, con permisos restrictivos. Construye la copia en un directorio temporal privado y solo la publica con un renombrado atómico cuando todos los artefactos y checksums están completos; si falla, limpia el directorio parcial. El validador de restore limita el archivo a 100.000 entradas y 100 GiB descomprimidos.

### Restore

- Detener Core API, worker de automatización y voice-worker antes de restaurar.
- Elegir una copia y verificar el manifiesto.
- Configurar `BACKUP_PATH`, `DB_CONTAINER`, `DB_USER`, `DB_NAME` y un `FILES_PATH` vacío.
- Si la copia está cifrada, configurar `AGE_IDENTITY` con la clave privada age correspondiente.
- Ejecutar explícitamente `bash ops/restore.sh --confirm`.
- El script no detiene servicios ni hace el cambio de tráfico por sí mismo. Antes de modificar la base de datos, valida el archivo tar con `ops/validate_archive.py` y rechaza rutas absolutas, traversal, enlaces simbólicos/duros y tipos especiales. También ejecuta `pg_restore --list` sobre el dump y exige un inventario no vacío antes de la operación destructiva. Restaurar en staging desechable antes de usarlo en producción.
- Ejecutar la restauración con permisos para cambiar propietario del volumen; por defecto deja los archivos con UID/GID 10001 (`appuser`). Se pueden ajustar con `FILES_UID` y `FILES_GID`.
- La restauración DB/archivos no es una transacción atómica; mantener los servicios detenidos y verificar integridad antes de reiniciarlos.

## 7. Code Studio workspace

- Los archivos del workspace se guardan en PostgreSQL, ligados al propietario y al proyecto. No se requiere un volumen adicional para estos archivos; los adjuntos de File Manager sí requieren `/data/clourithai/files`.
- Límites de workspace: 512 KiB por archivo, 10 MiB y 500 archivos por proyecto. Los ZIP se limitan a 10 MiB comprimidos y descomprimidos; se rechazan traversal, enlaces, archivos especiales, entradas cifradas, rutas de secretos, contenido binario y ratios de compresión sospechosos.
- La vista previa HTML es estática y aislada. No permite scripts, formularios ni conexiones de red. No usarla como prueba de ejecución de una aplicación real.



### Agent Hub execution boundary

- Agent Hub review decisions, including `approved_for_sandbox`, are metadata-only and never enable installation or code execution.
- Do not mount the Docker socket, host filesystem, production secrets, SSH keys or administrator credentials into Core API, automation-worker or voice-worker containers.
- Do not deploy third-party agent repositories as application containers or execute their install scripts during staging validation.
- Any future execution runner must be a separately reviewed disposable sandbox with immutable commit pinning, non-root execution, no host/Docker socket mounts, strict CPU/RAM/PID/disk/time limits, restricted network egress, ephemeral filesystem, secret-free environment and verified teardown.
- Staging acceptance must explicitly verify that an approved review record still returns `installation_enabled=false` and that no API route starts third-party code.

### Model Hub process boundary
- Keep the Core API at one replica while model pulls are managed by its in-process task registry. A pull is persisted in the database, but the live asyncio task and cancellation handle are process-local; routing cancellation to another API replica could incorrectly mark a still-running pull interrupted. Do not scale the Core API horizontally until model pulling and cancellation are moved to a dedicated single-consumer worker with durable leases/heartbeats and cross-process cancellation. This is separate from the automation worker, which already has PostgreSQL claim/concurrency tests.

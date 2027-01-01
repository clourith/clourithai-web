# ClourithAI Core API — prototipo interno v4

Estado: desarrollo en la rama `v4-architecture`. No está desplegado ni conectado a la web de producción.

## Funciones
- `GET /healthz`: comprobación básica.
- `GET /readyz`: comprueba Ollama y la base de datos.
- `GET /api/v1/models`: inventario de modelos instalados en Ollama.
- `POST /api/v1/chat`: conversación con Ollama y persistencia de turnos.
- Contexto de los últimos `CONVERSATION_CONTEXT_MESSAGES` mensajes por sesión.
- Selección de modelo limitada al inventario local de Ollama.
- `POST /api/v1/memories`: crea un recuerdo explícito.
- `GET /api/v1/memories/search`: búsqueda textual y filtros por ámbito, proyecto/sesión, categoría y estado.
- `GET /api/v1/memories/{id}`, `PATCH` y `DELETE`: consulta, edición y borrado de recuerdos.
- Los ámbitos son `global`, `project` y `session`.
- Los estados son `candidate`, `verified`, `contested` y `archived`.
- Cada recuerdo conserva procedencia, importancia, confianza y fecha de última verificación.
- Los recuerdos aportados explícitamente por el usuario se crean como `verified` por defecto; los datos propuestos por agentes/modelos deben enviarse como `candidate`, con `source_type` y `source_ref` identificables. Para fuentes no humanas, `source_ref` es obligatorio.

## API de memoria

Ejemplo de recuerdo global explícito:

```json
{
  "content": "El proyecto ClourithAI prioriza modelos locales y evita APIs de pago por defecto.",
  "scope": "global",
  "category": "project_preference",
  "importance": 5,
  "confidence": 1.0,
  "status": "verified",
  "source_type": "user",
  "source_ref": "explicit-user-instruction"
}
```

Ejemplo de propuesta de aprendizaje de otro modelo:

```json
{
  "content": "Propuesta de conocimiento pendiente de contrastar.",
  "scope": "global",
  "category": "learned_knowledge",
  "importance": 2,
  "confidence": 0.45,
  "status": "candidate",
  "source_type": "ollama:qwen2.5:7b",
  "source_ref": "learning-run-id"
}
```

La búsqueda de recuerdos sigue siendo textual (`ILIKE`). La base documental privada dispone además de embeddings y recuperación semántica con Ollama (`nomic-embed-text` por defecto), con aislamiento por propietario y procedencia de fragmentos.

## Reglas de memoria
- La API no guarda recuerdos por inferencia: solo cuando un cliente autorizado llama expresamente a la ruta de creación.
- Las salidas de modelos/agentes deben entrar como `candidate`; no se promocionan solas a `verified`.
- No enviar contraseñas, tokens, claves privadas ni secretos.
- El borrado elimina el registro de memoria; una futura capa de auditoría deberá registrar cambios sin duplicar el contenido sensible.
- La búsqueda no concede autorización: en esta fase la API usa un token de servicio, no identidad/propiedad por usuario.

## Variables
- `ENVIRONMENT=development` (usar `production` al desplegar).
- `API_TOKEN`: secreto largo aleatorio; obligatorio en producción.
- `OLLAMA_BASE_URL=http://ollama-api:11434`.
- `OLLAMA_MODEL=qwen2.5:3b`.
- `ALLOWED_ORIGINS=https://app.clourithai.es`.
- `REQUEST_TIMEOUT_SECONDS=120`.
- `DATABASE_URL=sqlite+aiosqlite:///./clourithai.db` para pruebas. En despliegue usar PostgreSQL, por ejemplo `postgresql+asyncpg://usuario:clave@postgres:5432/clourithai`.
- `CONVERSATION_CONTEXT_MESSAGES=20`.

## Migraciones de base de datos

Desde el directorio `backend`, configurar `DATABASE_URL` y ejecutar en una base de datos nueva/vacía:

```bash
alembic upgrade head
```

Para revisar el estado: `alembic current`.

Para generar futuras migraciones:

```bash
alembic revision --autogenerate -m "descripcion"
```

Revisar el archivo generado y probar upgrade/downgrade antes de integrarlo. Si una base de desarrollo ya fue creada con `metadata.create_all`, no ejecutar la migración inicial sobre ella: comprobar primero que contiene exactamente el esquema inicial y marcarla una sola vez con `alembic stamp head`. En una base nueva se usa `alembic upgrade head`.

## Learning Pipeline (primera fase)

Esta fase registra y compara resultados de modelos/agentes sin ejecutar automáticamente instrucciones contenidas en sus respuestas:

- `POST /api/v1/learning/runs`: abre una evaluación con objetivo, tipo de tarea y ámbito.
- `GET /api/v1/learning/runs`: lista evaluaciones.
- `PATCH /api/v1/learning/runs/{id}`: cierra una evaluación como `completed` o `archived` solo cuando todas sus observaciones estén revisadas o rechazadas.
- `GET /api/v1/learning/runs/{id}`: muestra el expediente y sus observaciones.
- `POST /api/v1/learning/runs/{id}/execute`: consulta secuencialmente hasta tres modelos ya instalados en Ollama usando el objetivo del expediente; cada respuesta se conserva como observación pendiente. Se solicita descargar el modelo de memoria (`keep_alive: 0`) antes de pasar al siguiente para reducir presión de RAM.
- `POST /api/v1/learning/runs/{id}/observations`: añade manualmente la respuesta de un modelo, agente o fuente externa con referencia de procedencia.
- `PATCH /api/v1/learning/observations/{id}`: registra revisión y puntuaciones humanas de relevancia, factualidad y utilidad (1–5).
- `POST /api/v1/learning/runs/{id}/candidates`: crea un recuerdo en estado `candidate` solo a partir de observaciones revisadas y vinculadas al expediente.

La API conserva el texto original de cada observación y metadatos de fuente. Las puntuaciones son una herramienta de revisión, no una prueba matemática de veracidad. La ejecución multi-modelo es secuencial, limitada a tres modelos locales instalados y no ejecuta herramientas ni código generado por ellos. No existe aún orquestación automática de consultas paralelas a múltiples modelos, verificación web automática, deduplicación semántica ni promoción automática a `verified`; son fases posteriores. El contenido de modelos se trata como dato no confiable.

Migración añadida: `migrations/versions/0002_learning.py`.

## Seguridad y despliegue
- En desarrollo local, `metadata.create_all` crea las tablas automáticamente. En staging/producción no se crean tablas al arrancar: ejecutar primero `alembic upgrade head` desde el directorio `backend`. La migración inicial está en `migrations/versions/0001_initial.py`.
- La autenticación multiusuario está implementada con sesiones HttpOnly, CSRF, Argon2id, rate limiting de login y revocación de sesiones al desactivar cuentas.
- Conversaciones, memorias, archivos, proyectos, integraciones y notificaciones están aislados por propietario. Los endpoints administrativos requieren rol admin.
- En producción, el token de servicio no se debe incluir en el navegador; las rutas user-scoped requieren sesión de usuario.
- La rama v4 sigue sin desplegarse en producción. No cambiar el webhook v3 ni el frontend de `main` durante el desarrollo.


## Hardware Advisor (primera fase)

- `GET /api/v1/system/hardware`: expone métricas del entorno del Core (CPU efectiva, RAM/cgroups, disco, carga media, uptime y sensores térmicos disponibles), solo para admin.
- `GET /api/v1/models/advisor`: compara los modelos instalados con recursos efectivos y reserva de sistema.
- `POST /api/v1/models/advisor/evaluate` y `/simulate`: evalúan candidatos y simulan ampliaciones de hardware.
- Model Hub permite buscar modelos, descargar, seguir progreso, cancelar, revisar historial y eliminar con confirmación; el tamaño se verifica en manifest oficial de Ollama cuando existe, o requiere confirmación manual del administrador.

Ejemplo de simulación:

```json
{
  "total_ram_gib": 64,
  "available_ram_gib": 52,
  "cpu_cores": 16,
  "disk_free_gib": 300,
  "gpu_vram_gib": 0
}
```

Estados de recomendación: `recommended`, `limited`, `not_recommended`, `incompatible`.

Las estimaciones son conservadoras y aproximadas. El tamaño descargado del modelo no equivale a su consumo real: contexto, cuantización, caché KV, concurrencia, backend y arquitectura pueden cambiar sustancialmente la RAM/VRAM necesaria. La detección de GPU/VRAM todavía es preliminar. El catálogo consulta modelos instalados en Ollama; el descubrimiento remoto de modelos, licencias y descarga con progreso se implementará en el siguiente bloque. El asesor no instala ni elimina modelos.


## Agent Hub (descubrimiento inicial)

- `GET /api/v1/agents/catalog/shortlist`: consulta metadatos actuales de Hermes, OpenHands, Aider, Continue y SWE-agent en la API pública de GitHub.
- `GET /api/v1/agents/catalog/search?q=...`: búsqueda de repositorios públicos por nombre, descripción y README, con paginación.
- Los resultados muestran URL, estrellas, forks, licencia declarada, lenguaje, rama principal, última actividad, temas y estado archivado.
- Los resultados externos siempre se marcan `review_required`; los repositorios archivados se marcan `blocked_archived`.
- `installation_enabled` permanece en `false`: este módulo solo descubre y clasifica candidatos. No clona, ejecuta ni instala código.
- Una licencia declarada por GitHub no equivale a una revisión legal. La instalación requerirá análisis de licencia, dependencias, actividad, procedencia, permisos, secretos, acceso de red y aislamiento antes de habilitarla.

La búsqueda utiliza la API pública de GitHub y puede estar sujeta a sus límites de uso. La shortlist es una lista inicial de proyectos conocidos, no un ranking exhaustivo ni una recomendación automática.


## Model Hub / Model Manager (primera fase)

Rutas protegidas por sesión autenticada y rol de administrador:

- `GET /api/v1/model-hub/installed`: inventario local de Ollama.
- `GET /api/v1/model-hub/installed/{name}/details`: detalles de un modelo instalado (`/api/show`).
- `GET /api/v1/model-hub/catalog/search?q=...`: búsqueda de metadatos públicos en Hugging Face. La licencia se muestra solo si el repositorio la declara; la compatibilidad Ollama queda como no verificada.
- `POST /api/v1/model-hub/pull`: inicia una descarga asíncrona solo después de una evaluación de hardware en el servidor. El cuerpo exige `name`, `estimated_size_bytes` y acepta contexto, cuantización, reserva RAM y `confirm_limited`.
- `GET /api/v1/model-hub/jobs` y `GET /api/v1/model-hub/jobs/{job_id}`: consultan fase, bytes y porcentaje cuando Ollama los informa.
- `POST /api/v1/model-hub/jobs/{job_id}/cancel`: solicita cancelar la tarea de descarga.
- `DELETE /api/v1/model-hub/installed/{name}` con `{"confirm":true}`: elimina un modelo instalado, salvo el modelo de recuperación protegido.

Límites y garantías de esta fase:

- Una descarga activa por proceso para reducir presión sobre RAM, CPU y disco.
- Los trabajos y su progreso se persisten en base de datos. Tras un reinicio, los trabajos que estaban en curso pasan a `interrupted`; no se afirma que se reanuden automáticamente.
- La cancelación interrumpe la petición de descarga al daemon Ollama; la limpieza de capas parciales depende de Ollama.
- `qwen2.5:3b` no se puede borrar desde esta API.
- No se ejecutan instalaciones automáticamente desde resultados de Hugging Face. El administrador debe elegir una referencia Ollama válida.
- El preflight se ejecuta en backend: bloquea candidatos `not_recommended` o `incompatible`; un candidato `limited` requiere confirmación explícita. El tamaño del archivo es una estimación introducida por el administrador, no una medición autenticada del catálogo; una cifra incorrecta puede falsear el resultado.
- El catálogo no valida licencias legalmente ni garantiza compatibilidad Ollama.

La interfaz Model Hub es solo para administradores. Los usuarios normales no pueden buscar, instalar, cancelar, actualizar ni eliminar modelos.

## Hardware Advisor: evaluación previa de modelos

- \`GET /api/v1/system/hardware\`: CPU, RAM disponible/total y disco visto por el contenedor del backend.
- \`GET /api/v1/models/advisor\`: evaluación aproximada de modelos ya instalados.
- \`POST /api/v1/models/advisor/evaluate\`: evalúa un candidato antes de descargarlo. Ejemplo de cuerpo:

\`\`\`json
{
  "name": "qwen2.5:7b",
  "size_bytes": 5000000000,
  "context_length": 8192,
  "quantization": "Q4_K_M",
  "reserve_ram_gib": 4
}
\`\`\`

La evaluación devuelve una categoría \`recommended\`, \`limited\`, \`not_recommended\` o \`incompatible\`; nunca inicia la descarga. El cálculo reserva memoria para otros servicios y aumenta la estimación al subir el contexto. El tamaño del archivo, la cuantización y el contexto no permiten conocer con exactitud el uso real: la VRAM no se detecta todavía de forma fiable, y los límites de Docker pueden hacer que las cifras del contenedor difieran de las del host. Antes de automatizar descargas, se deben contrastar las estimaciones con pruebas reales en el VPS.


## Autenticación de v4 (implementación inicial en rama aislada)

- El login web usa `POST /api/v1/auth/login`, `GET /api/v1/auth/session` y `POST /api/v1/auth/logout`.
- Configuración requerida antes de staging: `ADMIN_PASSWORD_HASH` (hash Argon2id generado fuera de la aplicación), `AUTH_PEPPER` (secreto aleatorio largo) y `API_TOKEN` (secreto interno servicio-a-servicio).
- El login crea una cookie opaca `HttpOnly; Secure; SameSite=Strict`; el valor de sesión se almacena como SHA-256 en la base de datos. El token CSRF se vincula mediante HMAC al secreto de sesión y debe enviarse también en `X-CSRF-Token` para peticiones mutables.
- El backend aplica un límite persistente de 10 intentos por IP durante 15 minutos. El Core debe permanecer accesible solo desde el proxy de confianza; `X-Real-IP` solo es fiable bajo esa condición.
- Las rutas Core aceptan el token de servicio o una sesión web válida. Las rutas mutables con sesión requieren CSRF; el token de servicio no requiere CSRF.
- Esto todavía no completa el despliegue seguro: falta configurar el proxy Nginx de mismo origen, aislar el puerto del Core en la red privada, verificar cabeceras proxy y probar integración extremo a extremo. No publicar el Core hasta completar esa fase.
- En la SPA se usarán rutas relativas y nunca se copiará `API_TOKEN` al navegador. No hay registro público ni contraseña predeterminada.


## Multiuser authentication and secret configuration (development work)

The v4 branch now contains the first implementation layer for named accounts:
- The first administrator is bootstrapped once, only when the `users` table is empty.
- Set `BOOTSTRAP_ADMIN_USERNAME` and `ADMIN_PASSWORD_HASH`; the latter must be an Argon2id hash, never a plaintext password.
- Set a random `AUTH_PEPPER` secret. The admin bootstrap does not run if this is missing.
- Normal users are created by the administrator through `POST /api/v1/admin/users`, and can be disabled through `PATCH /api/v1/admin/users/{user_id}/status`. Disabling revokes their active sessions.
- Administrator-only routes require the admin role and CSRF validation.
- Model catalogue search, pull, download-job controls, and deletion are administrator-only. Normal users' chat requests require an explicit local-model grant.
- Learning pipeline routes are temporarily administrator-only until ownership/sharing rules are implemented.
- Conversations and memories have user ownership fields; chat and memory access are filtered by the authenticated user.

### Initial secrets

Generate these locally or in a secure password manager; put them only in Coolify secrets/environment variables, never in Git:
- `AUTH_PEPPER`: high-entropy random secret.
- `ADMIN_PASSWORD_HASH`: Argon2id hash of the chosen admin password.
- `CREDENTIALS_ENCRYPTION_KEY`: URL-safe base64 encoding of exactly 32 random bytes (AES-256-GCM).
- `BOOTSTRAP_ADMIN_USERNAME`: initial admin username.
- `API_TOKEN`: service-to-service secret; it is not a substitute for an individual user session on user-scoped routes.

Example commands for generating values in a trusted local Python environment:

```python
import base64, secrets
from argon2 import PasswordHasher

print("AUTH_PEPPER=", secrets.token_urlsafe(48))
print("CREDENTIALS_ENCRYPTION_KEY=", base64.urlsafe_b64encode(secrets.token_bytes(32)).decode())
print("ADMIN_PASSWORD_HASH=", PasswordHasher().hash("REPLACE_WITH_A_LONG_UNIQUE_PASSWORD"))
```

The example password is a placeholder: replace it before generating the hash. Do not paste secrets into chat or commit them.

### Remaining before staging

The multiuser Core, encrypted credential vault, provider grants, owner-scoped project/file/knowledge data, administrative audit, model grants and login UI are implemented on this isolated branch and covered by automated tests. Paid-provider inference and enforceable per-user spend quotas are not implemented: budget_limit_micros is metadata only. Key rotation and real staging verification remain operational follow-ups. Do not deploy until the staging runbook, persistent storage, backup/restore and real-service checks have passed.


## Project & Task Service (initial private CRUD)

Implemented on the isolated `v4-architecture` branch; not deployed:
- `POST /api/v1/projects`, `GET /api/v1/projects`, `GET /api/v1/projects/{id}`, `PATCH /api/v1/projects/{id}`, `DELETE /api/v1/projects/{id}` (archive, not hard-delete).
- `POST /api/v1/projects/{id}/tasks`, `GET /api/v1/projects/{id}/tasks`, `GET /api/v1/tasks/{id}`, `PATCH /api/v1/tasks/{id}`, `DELETE /api/v1/tasks/{id}` (cancel).
- Project ownership is mandatory and derived from the authenticated user. Tasks inherit ownership through their project; clients cannot assign an owner.
- Subtasks must belong to the same project. Circular parent relationships are rejected.
- Mutating requests require the session-bound CSRF token. Cross-account resources return 404.
- Project events store minimal redacted metadata, not user-entered task/project titles.
- Migration: `migrations/versions/0006_project_tasks.py`.

Project/task UI now includes Kanban, subtasks, drag-and-drop status changes, a monthly calendar and due-date agenda. Private project workspace files support safe CRUD, ZIP import/export and isolated static HTML preview; code execution and terminal access remain disabled. Notifications and recurring automation are separate modules. Project sharing and hard deletion remain out of scope; archive/cancel semantics are used. TaskRun links only to approved Automation Center runs, and administrators do not receive silent access to private project content.


## Automation Center (initial n8n bridge)

Implemented on the isolated `v4-architecture` branch; not deployed:
- Administrator-managed templates are registered by a stable `workflow_key`.
- Only fixed n8n webhook paths (`webhook/<slug>` or `webhook-test/<slug>`) are accepted; users cannot supply URLs, hosts, ports, or webhook paths.
- Users can list enabled templates, request runs, confirm templates that require confirmation, inspect their own run history, and cancel runs before dispatch.
- Project tasks can launch an approved workflow through `POST /api/v1/tasks/{task_id}/runs`; `GET /api/v1/tasks/{task_id}/runs` returns the task owner's execution history. TaskRun records are linked to automation runs and updated with dispatch outcomes.
- Each run is owned by the requesting user. Other users receive 404 for its confirmation/cancellation and never see it in their run list.
- `Idempotency-Key` prevents duplicate dispatches per user.
- The bridge sends a timestamped HMAC-SHA256 signature and stable run ID to n8n. Redirects are disabled; raw upstream response bodies and secrets are not stored.
- Payload size is limited to 32 KB; bridge timeout is capped at 30 seconds.
- Migrations: `migrations/versions/0007_automation_center.py`, `0008_automation_access.py`, and `0009_task_run_automation_link.py`.
- Normal users see and run a template only after an explicit per-user grant from the administrator; access is denied by default. Admins can manage grants at `/api/v1/admin/users/{user_id}/automation-grants`.

Required server-side settings (never put these in frontend code or Git):
- `N8N_WEBHOOK_BASE_URL`: trusted n8n base URL, e.g. the internal service URL or the HTTPS n8n domain.
- `AUTOMATION_WEBHOOK_SECRET`: random secret of at least 32 characters, shared with the n8n verification workflow.
- `AUTOMATION_TIMEOUT_SECONDS`: optional timeout (default 20, hard cap 30 seconds).

API requests now enqueue durable run records; a separate worker is started with `python -m app.automation_worker` using the same backend image and database. PostgreSQL supports parallel workers via row locking; use a single worker with SQLite. The worker marks in-flight jobs interrupted after restart instead of blindly replaying uncertain external side effects. A successful 2xx means n8n accepted the webhook, not that every downstream action completed. n8n workflows must verify the signature, enforce an allowlist of actions, and treat input as untrusted. Recurring interval schedules, durable progress events, signed completion callbacks, private notifications, worker timeout handling and the Automation Center UI are implemented. The worker deliberately does not blindly retry uncertain external side effects. Per-action fine-grained scopes, external n8n workflow review and real staging callback verification remain operational requirements. Do not enable a template until its n8n workflow validates the HMAC and has been reviewed.


## Private frontend v4

The v4 frontend now includes a login gate, session restoration, logout, per-account chat session IDs, CSRF headers for chat, and calls the authenticated Core API at the same origin under `/api/v1`. The old direct n8n v3 webhook is not used by this v4 frontend. The chat endpoint also validates the session-bound CSRF token.

The Nginx image proxies `/api/` to `CORE_API_URL`. Configure this environment variable in the frontend service to the private Core API service address (default: `http://clourithai-core:8000`, without a trailing slash). Keep frontend and Core on a private Docker network; do not publish the Core port directly to the internet. TLS should terminate at the trusted reverse proxy.

The frontend includes authenticated login/session restoration, private conversation history, responsive module navigation, project/task and calendar views, Automation Center, Model Hub, Integration Hub, notifications, administrative controls, Agent Hub, Code Studio and file export actions. These features are implemented in the isolated branch and CI-tested; real browser/device testing against a deployed staging Core remains pending. No production deployment has been performed.


## Multi-model collaboration

- `POST /api/v1/collaboration/run`: authenticated, CSRF-protected local Ollama orchestration.
- `GET /api/v1/conversations?limit=...` and `GET /api/v1/conversations/{conversation_id}/messages?limit=...`: bounded private history listing and retrieval. Both enforce conversation ownership; the frontend sidebar uses these endpoints.
- `GET /api/v1/collaboration/modes`: available collaboration modes.
- `direct` uses one selected model; `peer_review` and the initial `team` mode use two distinct models sequentially.
- Model inventory and per-user model grants are checked server-side before execution.
- Each run is scoped to an owned conversation and reads/writes only that conversation's history.
- A process-local semaphore serializes collaborative runs to reduce memory pressure on the CPU-only VPS.
- The reviewer is instructed to treat the first model's draft as untrusted content and not to reveal private step-by-step reasoning.
- Peer review and council/planner outputs are not factual verification. Planner mode now decomposes work into 2–4 bounded tasks and runs local worker/integrator models sequentially; external evidence and tool-based verification remain future work.
- No external API provider is called by this module. Direct Ollama calls are made only to the configured local endpoint.
- CI run `53090082437` passed 30 tests, Alembic migrations through `0012_file_text_chunks`, JavaScript validation, Docker build and Nginx validation. Real Ollama staging verification is still pending.


## Integration Hub — GitHub read/write with explicit confirmation

- `GET /api/v1/integrations/providers`: lists supported and planned providers.
- `GET /api/v1/integrations/connections`: lists only the authenticated user's connections.
- `POST /api/v1/integrations/github/connect`: verifies a previously stored personal GitHub credential and links the account.
- `GET /api/v1/integrations/{connection_id}/github/repos`: lists repository metadata for that user's linked account.
- `DELETE /api/v1/integrations/connections/{connection_id}`: disconnects a single connection.
- The frontend can save credentials through `/api/v1/auth/credentials`, connect them, browse repositories, disconnect and revoke credentials.
- Revoking a credential also revokes dependent connections. A revoked credential can be replaced using the same label, then explicitly reconnected.
- GitHub requests use a fixed API origin and a fixed allowlist of read-only endpoints; no user-controlled URL is accepted.
- Credential ciphertext is AES-GCM encrypted with the user's provider as associated data; the token is never returned to the frontend.
- Normal users need an explicit administrator grant for provider `github`; each user can only access their own credentials and connections.
- Repository writes are not automatic: branch/file/PR actions require explicit confirmation and a token with matching GitHub scopes. Real-account integration testing and staging deployment remain pending.


## Private File Manager (initial implementation)

- `GET /api/v1/files`: list metadata for the authenticated user's own files.
- `POST /api/v1/files`: upload a file using multipart form data; initial default limit is 25 MiB, with a hard server cap of 100 MiB.
- `GET /api/v1/files/{file_id}/download`: download only if the file belongs to the current user; response is always an attachment.
- `DELETE /api/v1/files/{file_id}`: delete the user's own metadata and stored bytes.
- Filenames are reduced to a safe basename; storage keys are generated UUIDs and never use a client-supplied path.
- Files are stored outside the public web root under `FILE_STORAGE_PATH` (default `/data/clourithai/files`); metadata records owner, size, media type and SHA-256.
- The backend never executes uploaded files. MIME types are treated as hints, not trusted validation.
- **Deployment requirement:** mount a persistent writable volume at `/data/clourithai/files` for the Core container (UID 10001, `appuser`). Without that mount, files are container-local and may be lost on redeploy. Staging volume/backup/restore tests remain pending.
- Text/code artifacts can also be created with `POST /api/v1/files/generated`; structured PDF/DOCX generation and XLSX export from Markdown tables are available through the chat export actions. Text and supported documents can be extracted and indexed into private chunks, with semantic embeddings/RAG served through the local Ollama endpoint. Upload, archive, page, chunk, response and storage limits are enforced. Antivirus scanning, OCR, retention policies and a full malware-inspection pipeline remain future work.


## Private Knowledge Base — private semantic search and RAG

- `GET /api/v1/knowledge/search?q=...`: searches text chunks belonging only to the authenticated user.
- UTF-8 text and code extensions from the File Manager allowlist are indexed at upload or artifact creation.
- Indexing is bounded to the first 2 MiB of text per file, with 1,600-character chunks and 200-character overlap.
- Deleting a file also deletes its indexed chunks.
- Search returns short snippets and file IDs; downloading still passes through the File Manager's ownership check.
- Private semantic retrieval uses owner-scoped embeddings generated through local Ollama, bounded retrieval rows and a private RAG context in collaboration. Text/PDF/DOCX extraction is bounded and source references are returned when available. OCR, semantic fact verification and cross-account knowledge sharing are not provided.


## Estado vigente de los servicios v4

- **Automation Center:** worker separado, cola duradera, permisos revalidados, callback HMAC, progreso, notificaciones, timeout de callback y programaciones recurrentes por intervalos. Los efectos externos inciertos no se reintentan a ciegas.
- **Voice:** worker local faster-whisper CPU/int8 en contenedor separado; requiere despliegue y volumen `/models` en Coolify. El audio temporal se elimina.
- **Collaboration:** modos directo, peer review, team, council y planner de tres modelos con subtareas secuenciales; historial privado recuperable desde la barra lateral.
- **Integration Hub:** credenciales personales cifradas, GitHub lectura de repositorios y operaciones de escritura (ramas, archivos y pull requests) con confirmación explícita, grants y permisos del token.
- **File Studio:** archivos privados, generación desde chat a PDF/DOCX y exportación XLSX de tablas Markdown.
- **Notifications y Audit:** notificaciones privadas por usuario y registro administrativo de cambios.
- **Agent Hub:** búsqueda de agentes públicos; la instalación/ejecución arbitraria sigue desactivada hasta completar revisión y sandbox.
- **Staging:** existe un runbook en `docs/V4-STAGING-DEPLOYMENT-RUNBOOK.md`. El servicio de voz, Ollama, SearXNG, n8n y callbacks reales aún requieren validación en staging. No se ha desplegado v4 en el VPS de producción.
- El estado detallado y los límites conocidos se mantienen en `docs/V4-IMPLEMENTATION-STATUS.md`.


### Web Research

Set `SEARXNG_BASE_URL` to the private base URL of a trusted SearXNG instance (for example `http://searxng:8080`). When unset, `/api/v1/research/search` returns HTTP 503. Search results are external untrusted data; this module does not claim source verification or full-page fact checking. `WEB_RESEARCH_TIMEOUT_SECONDS` controls the outbound request timeout.


### Code Studio

`GET /api/v1/files/scaffolds` lists the allowlisted starter templates. `POST /api/v1/files/scaffolds` creates a ZIP in the authenticated user's private file space, enforces their storage quota, and returns a private download URL. Generated code is not executed or deployed.


### Private SearXNG deployment

A starter Compose stack is in `ops/searxng/`. Create the external Docker network `clourithai-private` once, deploy the Compose stack, and attach the Core API container to that network. Set `SEARXNG_BASE_URL=http://searxng:8080` and a long random `SEARXNG_SECRET` in Coolify. SearXNG has no published host port in this template. Pin tested image versions before production use; the template currently uses upstream tags for initial setup only.


### Recurring automations

Users can create interval schedules from enabled workflows that do not require per-run confirmation. Intervals are limited to 15 minutes–30 days and creation requires explicit confirmation, active provider/automation grants, and a configured n8n bridge. The worker materializes one queued run per due interval, coalesces missed intervals after downtime, and pauses schedules when ownership or permissions are no longer valid. Recurring execution remains subject to the normal signed n8n completion callback.


Agent Hub can produce a bounded CycloneDX 1.5 SBOM and query OSV for exact package versions found in supported lockfiles (`requirements.txt`, `package-lock.json`, `Cargo.lock`, `poetry.lock`) at a verified pinned commit. It does not execute repository code. Coverage is partial and is not a security certification; agent installation remains disabled pending a dedicated sandbox and broader supply-chain review.


### Project workspaces

Projects support private text/code workspace files with owner-scoped CRUD, relative path validation, SHA-256, optimistic concurrency, a 512 KiB per-file limit, and 10 MiB/500-file per-project limits. `.env` and private-key files are rejected. The Code Studio UI can create, open, edit, save, delete, export a workspace ZIP and import a bounded ZIP after validating paths, file types, sizes and compression ratios. Imported code is never executed. Code execution, terminal access and executable previews remain disabled.


The static HTML preview uses an opaque sandboxed iframe with a restrictive CSP. It does not execute scripts, submit forms, navigate the top-level page or make external connections. It is a visual HTML-only preview, not a runtime for application code.


### Multi-agent planner mode

The collaboration API supports a three-model planner flow: one model creates 2–4 bounded subtasks in JSON, a distinct local worker model solves them sequentially, and a third model integrates the results. All models must be installed and authorized for the current user. The flow does not execute tools or arbitrary code and treats plan/worker output as untrusted data. Sequential execution is intentional for CPU/RAM control; it is not a parallel agent swarm or a factual-verification guarantee.


Agent Hub also offers a bounded heuristic static scan of source files at a verified pinned commit. It reports paths, line numbers and rule IDs for selected risky patterns without returning source snippets or executing code. This is not a full SAST product or security certification and cannot approve installation.

# ClourithAI v4 — aislamiento multiusuario y seguridad de datos

Estado: contrato normativo con implementación parcial en backend y pruebas de regresión en curso.  
Ámbito: rama `v4-architecture`. No modifica producción ni la rama `main`.

## 1. Objetivo y regla principal

Cada cuenta debe operar dentro de un espacio de datos propio. La interfaz nunca es una frontera de seguridad: toda autorización se valida en el backend para cada petición y cada objeto.

**Denegar por defecto**: si no se puede demostrar que el usuario tiene acceso a un recurso, la operación se rechaza. No se debe confiar en identificadores enviados por el navegador, roles almacenados en el cliente, nombres de usuario, ni filtros de interfaz.

## 2. Identidad, sesión y autorización

- Identificar al usuario exclusivamente a partir de una sesión autenticada y validada por el servidor.
- Cookies de sesión: `HttpOnly`, `Secure`, `SameSite=Lax` (o más restrictivo compatible), rotación tras login y cambio de privilegios, caducidad e invalidación en logout.
- Proteger todas las operaciones mutables con CSRF cuando se use autenticación basada en cookies.
- Aplicar control de acceso en cada endpoint y cada operación sobre objetos (lectura, escritura, descarga, exportación, borrado y ejecución).
- Los roles iniciales son `admin` y `user`; los permisos efectivos se calculan en servidor. No aceptar un rol remitido por el cliente.
- Las cuentas normales no pueden crear administradores, cambiar roles, gestionar el catálogo global de modelos ni concederse permisos.

## 3. Propiedad y aislamiento de recursos

Todos los recursos privados deben tener un propietario inequívoco (`owner_user_id`) y, cuando corresponda, un espacio de trabajo (`workspace_id`). La base de datos debe aplicar claves foráneas y restricciones de integridad.

Recursos sujetos a aislamiento:
- conversaciones, mensajes, memoria y contexto recuperado;
- proyectos, tareas, ejecuciones, agentes y automatizaciones;
- archivos, adjuntos, resultados, exportaciones y artefactos generados;
- credenciales, configuraciones privadas, historial y notificaciones;
- trabajos en cola, logs y resultados de herramientas.

Reglas:
1. Toda consulta privada debe quedar acotada al usuario autenticado o a un permiso explícito de administrador.
2. En lecturas y mutaciones por ID, resolver el objeto dentro del ámbito autorizado; no hacer primero una búsqueda global por ID.
3. Las descargas y URLs de archivos deben volver a comprobar permisos en el momento de servir el contenido. No usar rutas predecibles como autorización.
4. Los trabajos en segundo plano deben conservar el propietario y el contexto de autorización; no confiar en el usuario incluido en el payload de una tarea.
5. Los resultados de búsqueda, RAG, memoria y herramientas deben filtrar por ámbito antes de construir el contexto enviado al modelo.
6. Las operaciones administrativas deben quedar auditadas y no deben exponer secretos.

## 4. Modelos y proveedores

- El administrador es el único que puede descubrir, descargar, instalar, actualizar o eliminar modelos.
- El uso de cada modelo se autoriza por usuario y por modelo, con permisos revocables.
- El acceso a proveedores de pago/API está desactivado por defecto para cuentas normales.
- Las credenciales de proveedores se guardan cifradas en el servidor; nunca se devuelven al navegador ni se escriben en logs.
- Antes de ejecutar una inferencia, validar permiso, proveedor, modelo, cuota y presupuesto. Registrar el consumo asociado al usuario.
- La interfaz solo muestra modelos autorizados; esta ocultación es informativa, no sustituye la validación del backend.

## 5. Aislamiento de herramientas e integraciones

- Cada integración se ejecuta con el mínimo privilegio y un ámbito de usuario explícito.
- No compartir credenciales personales entre usuarios salvo configuración administrativa deliberada y visible.
- Las llamadas MCP, n8n, GitHub y otras herramientas deben comprobar permisos antes de ejecutarse y volver a comprobarlos al acceder al resultado.
- Las automatizaciones no pueden elevar privilegios ni actuar como administrador por heredar el contexto de un proceso.
- Aplicar allowlists de destinos, límites de tiempo/tamaño, protección SSRF y validación de entradas en conectores que acceden a URLs.

## 6. Pruebas obligatorias de seguridad

Crear usuarios de prueba A y B y un administrador. Para cada tipo de recurso, verificar:

| Prueba | Resultado esperado |
|---|---|
| A lee un recurso de B por ID | 404 o 403, sin filtrar metadatos |
| A modifica o elimina un recurso de B | Rechazado; recurso intacto |
| A descarga un archivo de B | Rechazado |
| A consulta memoria/RAG de B | Cero resultados de B |
| A consulta tareas, logs o ejecuciones de B | Cero datos de B |
| A cambia su rol o permisos enviando JSON manipulado | Rechazado |
| A intenta administrar modelos o credenciales | Rechazado |
| A inicia trabajo y B consulta su resultado | Rechazado |
| Usuario revocado intenta usar un modelo | Rechazado inmediatamente |
| Sesión cerrada o caducada reutilizada | 401; no se entrega información |

También ejecutar pruebas positivas: cada usuario sí puede operar sobre sus propios recursos; el administrador puede realizar acciones administrativas autorizadas y cada acción queda auditada.

## 7. Casos de carrera y consistencia

- Comprobar autorización dentro de la misma transacción que realiza la mutación, o con una estrategia equivalente que evite TOCTOU.
- Revocar sesiones y permisos de forma efectiva para nuevas peticiones y nuevas ejecuciones.
- Los workers deben volver a validar permisos antes de ejecutar acciones sensibles, incluso si el trabajo se encoló antes de una revocación.
- Las claves únicas y relaciones deben evitar colisiones entre tenants y referencias cruzadas.

## 8. Observabilidad y privacidad

- Registrar actor, acción, recurso, resultado y marca temporal; no registrar contraseñas, tokens, cookies, claves API ni contenido privado innecesario.
- Los errores externos no deben revelar si un ID privado pertenece a otra cuenta.
- Definir retención, borrado y exportación de datos por usuario, incluidos archivos derivados y trabajos pendientes.
- Proteger los logs y métricas frente a consultas entre usuarios.

## 9. Criterio de aceptación

Este módulo solo se puede marcar como implementado cuando:
1. existe backend con autorización por objeto en todos los endpoints privados;
2. el almacenamiento y los workers mantienen el ámbito de usuario;
3. las pruebas negativas y positivas anteriores pasan en CI;
4. una revisión confirma que no hay rutas alternativas que omitan el control;
5. la documentación de despliegue y migración está actualizada.

**Importante:** este documento define el contrato de seguridad. No afirma que todos los controles estén ya implementados. La rama contiene frontend, Core API y workers; la presencia de estos componentes no demuestra por sí sola que todos los controles estén completos ni que la rama esté desplegada.


## 9. Estado de implementación verificado en la rama v4-architecture

La base de backend ya existe en `backend/app/`; este documento no sustituye al código. La revisión de la rama confirma:

- Sesiones opacas almacenadas como hash, cookie de sesión `HttpOnly; Secure; SameSite=Strict`, CSRF vinculado mediante HMAC y limitación persistente de intentos de login.
- Alta de cuentas exclusivamente mediante endpoint administrativo; desactivación de cuenta revoca sus sesiones activas.
- Autorización de modelos locales mediante concesiones explícitas por usuario; las operaciones del catálogo y los trabajos de descarga están reservados al administrador.
- Conversaciones y mensajes se consultan mediante una conversación propiedad del usuario autenticado; memoria, proyectos, tareas, archivos, workspace, integraciones y automatizaciones aplican filtros de propiedad.
- El worker de automatizaciones y sus resultados mantienen un propietario de usuario y permisos específicos.

Se ha añadido una prueba de regresión en `backend/tests/test_auth.py` que crea una conversación perteneciente a otra cuenta y verifica que el intento de añadir mensajes con una sesión distinta responde 404. La prueba se ejecuta en el workflow `Backend tests` de GitHub Actions.

### Pendiente antes de considerar el aislamiento completo

- Ejecutar y revisar el resultado de CI del commit que incorpora la nueva prueba.
- Ampliar pruebas negativas entre dos cuentas para cada recurso, incluidos resultados de workers, RAG, notificaciones y exportaciones.
- `max_concurrent` ya se aplica en chat y colaboración mediante leases persistentes. Una concesión exacta limita ese modelo; una concesión `local_models:*` limita el total de ejecuciones locales de la cuenta, incluso entre nombres de modelo distintos. Si ambas tienen límite, se reservan ambos ámbitos en una misma transacción: el límite exacto y el global se aplican simultáneamente. La reserva bloquea las filas de concesión en bases de datos que soportan `SELECT FOR UPDATE`, libera todos los slots al terminar y expira a los 15 minutos para recuperar capacidad tras una caída. Hay migración Alembic e índices de ámbito, además de pruebas de límite, liberación, wildcard, herencia, límites combinados y expiración. El CI ahora incluye PostgreSQL 16 para comprobar reservas concurrentes reales; la validación final de esa ejecución está pendiente.
- `budget_limit_micros` sigue siendo metadato administrativo: no se aplica ni se registra consumo porque los endpoints de inferencia del backend revisados usan Ollama local y todavía no existe un flujo de inferencia API de pago con medición fiable de costes. La integración GitHub usa un token personal para operaciones de repositorio, no para inferencia. Crear una concesión de proveedor o guardar una credencial no activa por sí mismo ninguna inferencia ni gasto de API. El alta y la revocación de credenciales registran ahora eventos de auditoría con proveedor y etiqueta, nunca el secreto. La medición de uso, límites de gasto y contabilidad por usuario deben implementarse junto con cualquier futuro proveedor de inferencia de pago, antes de habilitarlo a usuarios.
- La colaboración multi-modelo vuelve a consultar los permisos antes de cada invocación; hay una prueba de regresión que revoca el permiso del revisor mientras se ejecuta el modelo principal y comprueba que el segundo modelo no se invoca. Las invocaciones también respetan los leases de concurrencia.
- Revisar la revocación de permisos durante trabajos ya encolados y la aplicación efectiva de límites/cuotas de proveedores.
- Validar la migración `0020_model_execution_leases` en PostgreSQL y realizar pruebas concurrentes multi-proceso en staging.
- Completar la verificación de despliegue en staging, proxy privado y persistencia. No se debe desplegar esta rama en producción hasta superar estas comprobaciones.

La existencia de código y pruebas no equivale a una certificación de seguridad ni demuestra que el entorno de producción esté protegido; el despliegue v4 permanece separado.

## 9. Integration connection audit trail

GitHub connection creation/reactivation and disconnection create owner-attributed
audit events (`integration.connected` and `integration.disconnected`) tied to the
connection ID. Disconnect locks the owner-scoped connection row and records only
the first transition to `revoked`; repeated or concurrent disconnect requests
are idempotent and do not duplicate audit events. Revoking a provider credential
locks the credential row first, then locks and revokes its active owned
connections, recording one `integration.disconnected` event per transition
with reason `credential_revoked`; repeating an already-completed credential
revocation does not duplicate events. GitHub connect and use operations acquire
the same credential-first lock order and retain the lock through the upstream
request and local audit commit. Thus an in-flight operation either completes
before revocation commits, or observes the revoked credential; new requests
cannot pass the credential check after revocation. The event metadata is limited to provider, external
account name, label, scopes and the non-secret revocation reason; access tokens,
encrypted credential material and authorization headers must never be copied
into audit details. Branch creation, file commits and pull-request creation
retain their separate action audit events.


## 10. GitHub write idempotency and reconciliation

GitHub branch creation, file commits and pull-request creation require an
owner-scoped connection, an explicit confirmation and a caller-supplied
`Idempotency-Key`. A durable `integration_operations` row is committed before
the external write. Its unique scope is owner + connection + operation + key;
the stored SHA-256 request fingerprint prevents reusing a key with changed data.

A successful operation stores its response and action audit event in the same
local transaction. Repeating the same key and payload returns the stored result
without another GitHub call or duplicate audit. Concurrent reservations are
serialized by the database uniqueness constraint. Transport/server failures
after the external write begins are recorded as `unknown`; the same key is
non-replayable and the owner can inspect it through the operation-status route.
The frontend retains the key in session storage until it receives a successful
response.

The reservation commit releases the initial connection locks, so the backend
reacquires credential→connection locks before contacting GitHub. Credential
revocation uses the same lock order. A process crash after GitHub accepts the
write but before the local success transaction commits leaves an
`in_progress` record. It is intentionally not replayed automatically: operators
must inspect GitHub and reconcile the external state. The local database and
GitHub REST API do not share an atomic transaction; this mechanism prevents
blind duplicate replays but does not claim distributed exactly-once execution.


## 15. Hugging Face catalogue response budget

- Model discovery calls the fixed Hugging Face model-list endpoint with redirects disabled, streams at most 2,000,000 decompressed bytes, then limits JSON structure to 100 nesting levels and 50,000 nodes before normalizing at most the requested 50 cards.
- Catalogue discovery is metadata-only and never implies Ollama compatibility or starts a model download. Oversized, malformed or over-complex responses fail closed as an unavailable catalogue.
- Regression tests cover a valid card, excessive declared response size, malformed JSON and excessive nesting. Live Hugging Face availability remains a staging check.

## 14. Model Hub registry manifest budget

- Ollama registry manifests used for model-size preflight are fetched with redirects disabled and streamed with a 1,000,000-byte decompressed response ceiling before JSON parsing. Decoded JSON is capped at 100 nesting levels and 50,000 nodes; the manifest envelope and `layers` collection must have the expected types. Malformed, over-complex or oversized manifests are treated as unavailable and cannot silently approve a download size.
- Ollama model-pull progress is newline-delimited JSON and is consumed from byte chunks with a 65,536-byte maximum per event line. Fragmented events are reassembled across chunks; overlong lines fail the pull rather than allowing unbounded line buffering.
- Local Ollama `/api/version`, `/api/tags` and `/api/show` metadata responses are streamed with endpoint-specific decompressed byte budgets (64 KB, 2 MB and 1 MB respectively), then bounded to 100 JSON nesting levels and 50,000 nodes. The inventory is limited to 5,000 model entries; malformed, oversized or structurally excessive metadata fails closed.
- Local RAG embedding calls stream Ollama `/api/embed` responses with an 8 MB decompressed ceiling and a 300,000-node JSON budget, sized for the configured maximum of 16 vectors × 16,384 dimensions. Legacy `/api/embeddings` responses and the model-tag inventory used by the RAG module are capped at 1 MB; the inventory is limited to 5,000 entries. Oversized or structurally excessive responses fail closed before vector parsing or indexing.
- The core API's public model-list, chat model-verification and readiness routes now use the same bounded streaming reader for `/api/tags`; model entries require a non-empty name of at most 200 characters. Redirects are disabled and malformed, oversized or invalid inventories return a controlled unavailable response rather than parsing an unbounded body.
- The Core API applies a pure ASGI request-body limit of 32 MiB to HTTP requests, with a narrowly scoped 105 MiB budget for `POST /api/v1/files` to preserve the separately enforced 100 MiB absolute upload cap plus multipart framing. It rejects excessive declared `Content-Length` before invoking the route and counts streamed body chunks as a second enforcement layer, returning HTTP 413 on overflow; non-HTTP scopes are passed through unchanged. The larger upload budget does not apply to other routes.
- The administrator must still explicitly confirm a fallback size estimate when the official manifest cannot be verified. No model is downloaded by this preflight.
- Regression coverage checks a valid manifest, oversized declared body and malformed JSON. Live registry and model-pull staging remain separate checks.

## 13. Web Research response budgets

- SearXNG search responses are consumed with streaming and a 2,000,000-byte decompressed limit before JSON parsing. Decoded JSON is capped at 100 nesting levels and 100,000 nodes. Invalid/oversized declared lengths, oversized bodies, malformed JSON and non-object/over-complex payloads fail closed; only normalized result fields are returned to the user.
- The configured SearXNG endpoint remains server-managed, redirects are disabled, and returned URLs are filtered for unsafe schemes, credentials and local/private literal IP addresses. Search results remain untrusted external content and are never treated as instructions.
- Tests cover streamed response normalization, valid JSON, oversized declared size and malformed JSON. Private SearXNG deployment and live staging tests remain outstanding.

## 12. Integration Hub external response budgets

- GitHub account and repository reads use streamed response handling with a 2,000,000-byte decompressed body ceiling before JSON parsing, then cap decoded JSON at 100 nesting levels and 100,000 nodes. Invalid or oversized responses fail closed with a gateway error; credentials are never included in the error detail.
- The cap is an availability safeguard for the currently supported profile and paginated repository-list endpoints. It is not a general-purpose GitHub API proxy; endpoints and origins remain fixed in code, redirects are disabled, and repository writes retain their explicit confirmation and idempotency controls.
- Regression coverage checks a valid response, an oversized declared body and malformed JSON. A live GitHub token test remains a staging task.

## 11. Agent Hub dependency inspection resource limits

The Agent Hub security inventory is a read-only inspection feature. It never executes repository code, package lifecycle scripts, workflows or installers. The current v4-architecture implementation applies these explicit bounds:

- Both the dependency inventory and static source scanner stream GitHub recursive tree JSON and cap it at 8,000,000 decompressed bytes before parsing. Decoded JSON is limited to 100 nesting levels and 500,000 nodes, and the parsed tree is additionally limited to 50,000 entries. Truncated GitHub trees are rejected rather than treated as complete.
- Agent Hub repository review and curated shortlist metadata are fetched with redirects disabled and a 1,000,000-byte decompressed budget per GitHub response, with the shared JSON depth/node limits applied before normalization. Invalid, oversized or malformed metadata is reported as unavailable; it cannot authorize installation or execution.
- At most eight supported lockfiles are inspected per repository revision. GitHub Contents API JSON is streamed and capped at 1,500,000 bytes for lockfiles and 400,000 bytes for source files before decoding base64; each decoded lockfile is limited to 1,000,000 bytes, each source file to 256,000 bytes, and lockfile parsing to 5,000 exact dependencies per file. Parsed package-lock JSON also uses the 100-level/500,000-node structural budget before traversal.
- At most 200 exact dependency versions are sent to OSV in one batch. The OSV response is streamed and capped at 2,000,000 decompressed bytes, with the same 100-level/500,000-node JSON structure limits; malformed, oversized or incomplete responses are never reported as a clean scan.
- OSV vulnerability records require a valid non-empty identifier. Invalid records, malformed aliases, truncated vulnerability lists and missing batch results mark the scan partial. The UI displays findings from partial results and explicitly warns that additional findings may be missing.
- These limits are availability safeguards, not proof of package safety. The report covers only exact versions found in supported lockfiles and is not a full dependency graph, malware scan, license review or installation approval.

The corresponding regression tests cover lazy lockfile iteration, malformed OSV records, bounded OSV response parsing, and bounded GitHub tree JSON parsing. The last two tests must be confirmed by completed successful GitHub Actions runs before this section is considered CI-verified.

- GitHub branch creation, file commits and pull-request creation now stream successful write responses and cap decompressed JSON at 256,000 bytes and 20,000 nodes (maximum depth 50). Branch/file preflight metadata is also streamed under the same budget. Successful commit and pull-request payload fields are type-checked and GitHub URLs are constrained to the expected HTTPS host. Oversized or malformed write responses fail closed; uncertain network outcomes remain non-retryable until reconciled.

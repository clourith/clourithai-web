# ClourithAI v4 — estado de implementación

Última revisión: 2027-01-01. Rama de desarrollo: `v4-architecture`.

**Aviso:** esta rama no está desplegada. La web actual, `main`, el webhook n8n v3 y los servicios del VPS permanecen separados. No ejecutar migraciones ni sustituir el webhook de producción durante esta fase.

## Implementado en backend (primera fase)

| Área | Estado real |
|---|---|
| Backend FastAPI y configuración | Base implementada; endurecimiento y pruebas de despliegue pendientes |
| Persistencia SQLAlchemy y Alembic | Migraciones hasta 0022, incluyendo archivos, embeddings, notificaciones, auditoría, revisiones de agentes fijadas, programaciones recurrentes, workspace de proyectos y ledger de idempotencia GitHub; upgrade head validado por CI |
| Login multiusuario | Login, sesiones opacas, Argon2id, CSRF, bloqueo de cuentas y revocación de sesiones |
| Permisos de modelos | Grants por usuario/recurso; catálogo/descargas/model manager reservados a admin |
| Credenciales API personales | Almacenamiento cifrado y listado enmascarado; adaptadores que consuman/decrifren credenciales de forma efímera pendientes |
| Conversaciones y memorias | Ownership por usuario, historial privado, CRUD de memoria y recuperación semántica local; revisión de calidad del aprendizaje, duplicados exactos y fuentes; borrado/exportación completa y validación real en VPS pendientes |
| Learning Pipeline | Registro de observaciones, revisión y creación de candidatos; evaluación más completa y aislamiento de datasets pendientes |
| Model Hub | Búsqueda Hugging Face, inventario Ollama, descargas persistidas, progreso, cancelación, protección del respaldo, tamaño verificado mediante manifiestos OCI del registro oficial (incluidos namespaces) y preflight de hardware obligatorio; comprobación de runtime para Qwen4; UI admin inicial | Compatibilidad real de cada variante/formatos no se deduce solo del nombre; licencias requieren revisión por modelo; staging e inferencia real pendientes |
| Hardware Advisor | CPU/RAM/disco y evaluación heurística; detección fiable de VRAM y calibración real pendientes |
| Integration Hub | GitHub personal cifrado por usuario; lectura de repositorios, creación de ramas, commits de archivos y pull requests con confirmación y auditoría; auditoría de conexión/reactivación y desconexión idempotente, incluida revocación en cascada al retirar la credencial, sin secretos; operaciones GitHub y revocación serializadas con bloqueo PostgreSQL de credencial→conexión; ledger durable de idempotencia por usuario/conexión/operación, hash de payload, replay de respuesta exitosa y consulta de estado; UI conserva la clave en sessionStorage para reintentos de la misma acción; estados ambiguos quedan bloqueados y requieren reconciliación | Prueba concurrente de reservas idempotentes en PostgreSQL superada en CI; retención/limpieza del ledger y prueba con token real en staging; OAuth, GitLab, Drive, MCP, navegador y conectores adicionales pendientes |
| File Manager / File Studio | Subida, listado, descarga y borrado privados; generación de documentos y artefactos; indexación PDF/DOCX; cuota por usuario, SHA-256; plantillas de proyectos ZIP (web, FastAPI, Python CLI y Godot 2D) guardadas en el espacio privado | Montaje de volúmenes en Coolify, backup/restore real, antivirus, previews y OCR pendientes |
| Knowledge Base | Búsqueda textual privada y recuperación semántica local con embeddings Ollama; índice separado por usuario/modelo, reindexado explícito y consulta top-k con similitud coseno; límite de recuperación de 2.500 embeddings alineado con el máximo de fragmentos indexables por operación; RAG conectado a colaboración/chat local, fuentes de documentos devueltas y mostradas en UI; extracción de texto de PDF/DOCX, límites de páginas/tamaño y prueba DOCX; pruebas de aislamiento y de inyección de contexto | OCR de documentos escaneados, evaluación de relevancia y prueba real en VPS pendientes. Requiere instalar el modelo de embeddings configurado (por defecto `nomic-embed-text`) y reindexar después de subir nuevos documentos |
| Agent Hub | Catálogo y búsqueda GitHub, revisión preliminar fijada a SHA, inventario de manifiestos/scripts, SBOM CycloneDX 1.5 y consulta OSV parcial de versiones exactas en lockfiles; parser de lockfiles acotado a 5.000 dependencias por archivo, respuestas OSV incompletas o con registros de vulnerabilidad malformados marcadas como parciales, lockfiles omitidos/truncados marcados como parciales, ecosistema OSV `crates.io` para Cargo y PURL npm con namespace escapado y límite global de 500 hallazgos que también cubre archivos de secretos; auditoría | Análisis estático profundo, escaneo completo de dependencias, worker de instalación aislado y rollback pendientes; instalación sigue desactivada |
| Projects & Tasks | CRUD privado, subtareas, Kanban de cinco estados con cambio de estado por arrastre, resumen de avance calculado desde tareas terminadas, prioridades, fechas, agenda de vencimientos y calendario mensual navegable con eventos por día, workspace privado de archivos de proyecto con edición, import/export ZIP y preview HTML estática aislada; eventos mínimos con feed de actividad privado, archivado y aislamiento probado |
| Automation Center | Plantillas n8n aprobadas, grants por usuario, cola duradera, worker separado, confirmación, cancelación antes del despacho, idempotencia, callback HMAC, eventos de progreso HMAC con secuencia/monotonicidad, persistencia y barra accesible, notificaciones y programaciones recurrentes de 15 min a 30 días con pausa automática si se revoca acceso, recuperación conservadora de despachos `dispatching` como `running`/`n8n_delivery_uncertain`, entrega ambigua por timeout/transporte/HTTP 5xx/excepción inesperada sin reenvío, callback HMAC tardío y timeout configurable para callbacks ausentes y notificación única de fallo | Worker/bridge/callback reales en Coolify, workflow n8n real de progreso, retries/backoff seguros y ejecución end-to-end en staging pendientes |
| TaskRun | API privada de ejecución asociada a tareas, historial por propietario, estados vinculados a AutomationRun y despacho por worker; callbacks actualizan estado final; cancelación remota después del despacho pendiente |
| Multi-Agent Collaboration Engine | API local de modos directo/doble revisión/equipo, Consejo de tres modelos y Planificador de tres modelos con descomposición, workers secuenciales e integración; selección de modelos, grants por usuario, historial privado y UI integrada | Debate iterativo, cola duradera, cancelación granular y verificación factual con herramientas pendientes |

## Especificado, pero todavía no implementado


- La interfaz de login, administración, proyectos/tareas, Kanban, calendario y actividad ya está conectada a sus APIs privadas. Sigue pendiente la revisión end-to-end con navegador real, cuentas admin/usuario, sesión expirada, permisos revocados y tamaños móviles.
- Automation Center: cola duradera, worker separado, scheduling recurrente, notificaciones, callback HMAC, expiración por timeout, estados visibles y duración de ejecuciones con refresco periódico ya están implementados y cubiertos por pruebas. Siguen pendientes retries/backoff seguros, configurar el worker/bridge y credenciales en Coolify/n8n, incorporar los eventos firmados a workflows reales y completar pruebas end-to-end en staging.
- File Manager, File Studio y Knowledge Base con recuperación semántica privada ya tienen backend y UI inicial; OCR, evaluación de relevancia y prueba real en VPS siguen pendientes.
- Navegador aislado y verificación/citación de páginas completas. Web Research tiene API SearXNG y UI; requiere desplegar el servicio privado.
- Integration Hub: GitHub permite lectura, ramas, commits y pull requests con confirmación, permisos y auditoría; la conexión y revocación de credenciales registran transiciones sin secretos, con revocación idempotente de conexiones; las pruebas de carrera de revocación se ejecutan también contra PostgreSQL; las llamadas a GitHub siguen probadas con respuestas simuladas. Las escrituras exigen Idempotency-Key y reservan una operación duradera antes de contactar GitHub; una repetición con la misma clave/payload devuelve la respuesta almacenada, mientras que payload distinto o estado ambiguo devuelve 409 sin repetir el efecto externo. Se puede consultar el estado por propietario; la carrera de reserva idempotente ya se valida contra PostgreSQL en CI; falta política de retención/limpieza y prueba con token real en staging. OAuth y conectores adicionales siguen pendientes.
- Agent installation pipeline: revisión de licencia/dependencias, pin de versiones, aislamiento, rollback y permisos mínimos.
- Image Studio, Video Studio, Music Studio y Game Studio.
- Code Studio tiene generación de ZIP para web, FastAPI, Python CLI y Godot 2D; workspace privado editable por proyecto, import/export ZIP validado y vista previa HTML estática sin scripts ni red. Terminal aislada, preview dinámico, depuración, colaboración en tiempo real y conexión segura a repositorios pendientes.
- ClourithAI Core de aprendizaje avanzado: evaluación multi-modelo, deduplicación, contradicciones, datasets versionados, LoRA/fine-tuning y rollback. La primera API de colaboración local (directo/doble revisión) está implementada y pasa las pruebas automatizadas; la prueba real con Ollama en staging sigue pendiente.
- Execution Lab aislado para investigación y pruebas autorizadas.
- Desktop Companion para Windows, después macOS/Linux.
- System Monitor completo, métricas históricas y alertas.
- Simulador de hardware futuro avanzado.
- Compartición explícita de proyectos y conocimiento global con permisos.
- Pruebas de carga, threat modelling final, auditoría de secretos, backup/restore y despliegue staging.

## Decisiones de seguridad que no deben relajarse

1. Cada usuario es propietario de sus conversaciones, recuerdos, proyectos, tareas, archivos y credenciales.
2. El administrador gestiona plataforma, usuarios, modelos y permisos, pero no obtiene acceso silencioso al contenido privado de otros usuarios.
3. Los modelos y agentes solo se instalan/actualizan/eliminan por el administrador.
4. Los modelos API/de pago y los que tienen cuotas permanecen desactivados para usuarios normales hasta conceder permisos explícitos.
5. Credenciales API nunca se muestran completas ni se incluyen en logs/prompts/frontend.
6. Los conectores separan permisos read/write/execute/delete/admin. Las acciones externas sensibles requieren confirmación.
7. Agentes, documentos, repositorios y respuestas de modelos se consideran entradas no confiables.
8. No se habilita ejecución de código arbitrario en el proceso principal ni acceso de agentes al socket Docker o a secretos globales.
9. El aprendizaje no incorpora conversaciones privadas automáticamente ni promociona respuestas de modelos a conocimiento verificado sin revisión.
10. No desplegar la rama v4 hasta completar pruebas multiusuario, proxy/BFF, migraciones, backups, aislamiento de workers y revisión de seguridad.

## Validación CI

- La ejecución `53085188244` pasó backend tests y migraciones tras reparar los fallos anteriores.
- La ejecución `53085826908` pasó los tests de proyectos/tareas y migraciones para la primera implementación.
- La ejecución `53085969566` pasó los tests y migraciones tras añadir prevención de ciclos en subtareas y validación de nombres no vacíos.
- La ejecución `53088983945` (commit `528abb3`) pasó 27 pruebas, migraciones Alembic, validación JavaScript, build Docker y Nginx.
- La ejecución `53089724823` pasó 30 pruebas, migración `0011_user_files`, validación JavaScript, build Docker y Nginx.
- La ejecución `53089880482` pasó 30 pruebas, migraciones, validación JavaScript, build Docker y Nginx tras añadir creación de artefactos de texto/código.
- La ejecución `53090082437` pasó 30 pruebas, migraciones hasta `0012_file_text_chunks`, validación JavaScript, build Docker y Nginx para la búsqueda privada de documentos.
- Estos resultados son pruebas automatizadas de backend, no equivalen a una auditoría de seguridad ni a una prueba en el VPS.

## Siguiente orden de trabajo

1. Terminar y auditar autenticación, ownership, cuotas y secretos; añadir pruebas de revocación y rutas privadas.
2. Completar TaskRun + Automation Bridge n8n con permisos por usuario, confirmación, eventos de progreso firmados y pruebas de staging; mantener cancelación remota desactivada hasta validar el protocolo.
3. Crear la UI real de login, administración y proyectos/tareas.
4. Completar Model Hub/Hardware Advisor con fuentes, estimaciones y límites verificables.
5. Integrar la recuperación semántica privada con el chat (RAG con citas), añadir extracción PDF/DOCX y evaluación de relevancia; después completar memoria semántica y Learning Pipeline.
6. Integration Hub y Agent installation pipeline.
7. File/Knowledge/Web/Code Studios.
8. Image/Video/Music/Game Studios.
9. Desktop Companion, System Monitor y Execution Lab.
10. Staging, pruebas de carga/seguridad, backup/restore y despliegue gradual.

Los módulos solo pasan a «implementados» cuando existe código, pruebas y documentación coherente. Una especificación o maqueta visual no cuenta como funcionalidad terminada.


## Avance de Knowledge Base — embeddings locales

- Migración `0013_knowledge_embeddings`: tabla de embeddings vinculada a cada fragmento y propietario, con cascada al borrar el fragmento/usuario.
- `backend/app/knowledge_rag.py`: `POST /api/v1/knowledge/reindex` genera embeddings en Ollama por lotes de 16 para los documentos del usuario autenticado; `POST /api/v1/knowledge/retrieve` vectoriza la consulta y devuelve los fragmentos top-k por similitud coseno. La función interna `retrieve_context_for_prompt` alimenta el endpoint de colaboración/chat sin guardar los fragmentos recuperados como mensajes del usuario.
- Modelo configurable mediante `CLOURITHAI_EMBEDDING_MODEL`; valor predeterminado `nomic-embed-text`. No descarga el modelo automáticamente: si no está instalado, devuelve un error explícito y el administrador debe instalarlo desde Model Hub.
- La recuperación filtra por propietario tanto en el índice como en los fragmentos y los archivos originales. La prueba `test_semantic_retrieval_is_scoped_to_current_user` comprueba que no se filtran documentos de otra cuenta.
- Estado: RAG conectado al flujo de colaboración/chat y UI con enlaces a los archivos fuente. El chat solo usa documentos previamente indexados del usuario autenticado; si el modelo de embeddings no está disponible, responde sin contexto documental e informa el estado en la respuesta API.

- Extracción documental: `files.py` extrae texto de PDF (hasta 250 páginas) y DOCX (con límite de tamaño descomprimido), además de formatos de texto/código. Los documentos escaneados sin capa de texto requieren OCR, aún no implementado.

- Validación CI de la fase RAG + PDF/DOCX: ejecución `53091418632` completada correctamente: 32 pruebas, registro de rutas semánticas en OpenAPI, migraciones Alembic, validación JavaScript, build Docker y Nginx. Sigue siendo CI automatizado; falta probar el flujo con el Ollama real del VPS y un modelo de embeddings instalado.


## File Studio — generación de artefactos

- `POST /api/v1/files/generated/structured` crea DOCX, PDF, XLSX y ZIP en el espacio privado del usuario y devuelve una URL de descarga protegida por sesión.
- DOCX/PDF aceptan texto y encabezados Markdown básicos; XLSX recibe una matriz JSON y fuerza las celdas a texto para evitar inyección de fórmulas; ZIP acepta hasta 50 archivos de texto, solo nombres simples y sin rutas.
- Los archivos generados respetan el límite configurado y se almacenan con SHA-256. DOCX/PDF generados también se incorporan a la indexación documental privada.
- La UI del File Manager incluye un formulario para estos formatos. La generación directa por instrucciones desde el chat requiere un puente de herramientas, aún pendiente.

- Validación CI de File Studio: ejecución `53091763661` completada correctamente: 33 pruebas, rutas semánticas en OpenAPI, migraciones Alembic, validación JavaScript, build Docker y Nginx. Incluye pruebas de generación DOCX/PDF/XLSX/ZIP, descarga privada, protección contra fórmulas en XLSX y rechazo de rutas ZIP.


## Cuotas de almacenamiento por cuenta

- Límite configurable mediante `MAX_USER_STORAGE_BYTES` (por defecto 1 GiB por usuario), aplicado en backend a subidas y artefactos generados.
- `GET /api/v1/files/quota` devuelve bytes usados, disponibles, límite y porcentaje. File Manager muestra el consumo.
- Las comprobaciones de cuota bloquean la operación antes de escribir el archivo y usan bloqueo de fila de usuario en bases de datos que lo soportan para reducir carreras entre subidas simultáneas.

- Validación CI de cuotas por usuario: ejecución `53092015674` completada correctamente: 33 pruebas, rutas semánticas en OpenAPI, migraciones Alembic, JavaScript, build Docker y Nginx. Incluye bloqueo por exceso de cuota tanto en subidas como en artefactos generados.

- Seguridad de autenticación: `X-Real-IP` solo se acepta desde peers incluidos en `TRUSTED_PROXY_IPS`; por defecto se usa la IP del peer inmediato. La lista debe configurarse tras verificar la red real del proxy en Coolify/Traefik.


## Dictado por voz en el chat

- El compositor incorpora un botón de micrófono que inicia/detiene el reconocimiento de voz del navegador mediante Web Speech API (SpeechRecognition / webkitSpeechRecognition).
- Idioma predeterminado: español de España (es-ES). Los resultados provisionales aparecen mientras se habla y el texto final queda en el campo de mensaje para editarlo antes de enviarlo; nunca se envía automáticamente.
- La interfaz muestra estados de escucha, errores y permisos, y conserva el borrador que ya estuviera escrito.
- Requiere HTTPS y un navegador compatible (principalmente Chrome/Edge actuales). Si el navegador no ofrece SpeechRecognition, el botón informa de ello.
- La API Web Speech puede utilizar un servicio de reconocimiento del proveedor del navegador y su tratamiento del audio depende del navegador/configuración. Esta implementación no instala Whisper ni procesa el audio localmente en el VPS. Para dictado totalmente local se deberá añadir más adelante un motor Whisper.cpp/faster-whisper en infraestructura propia.

- Validación CI del código de dictado: ejecución `53092296321` completada correctamente. Pasaron pytest, validación de rutas semánticas, migraciones, comprobación JavaScript, build Docker frontend y validación Nginx. La CI no sustituye una prueba manual de permisos de micrófono en un navegador real.


## Automation Center — worker y callback de finalización

- Todas las ejecuciones de tareas se despachan mediante el worker durable; el proceso API solo persiste y confirma la solicitud.
- El worker vuelve a comprobar cuenta activa, plantilla habilitada y grant vigente justo antes del envío a n8n.
- Se añade `backend/Dockerfile.worker` para un servicio separado sin puerto público.
- Un HTTP 2xx de n8n ya no se interpreta como ejecución completada: el estado permanece `running` hasta el callback firmado HMAC `POST /api/v1/automation-callback/{run_id}`.
- El callback autentica timestamp (ventana de cinco minutos), run_id y cuerpo; actualiza AutomationRun y TaskRun de forma atómica e idempotente.
- Pendiente de staging: desplegar el servicio worker, configurar variables/secretos, actualizar los workflows n8n para llamar al callback y probar reintentos, fallos, reinicios y cancelación.


## Revisión de coherencia UI/backend

- La rama contiene pantalla de login y logout, navegación privada, administración inicial de usuarios y permisos, selector de modelos para colaboración, vistas de proyectos/tareas, Automation Center, Integration Hub, Agent Hub, File Manager y Model Hub.
- Estas pantallas iniciales no equivalen a UX final ni a validación real de navegador. Deben probarse con roles admin/usuario, sesión expirada, permisos revocados, tamaños móviles y errores de backend antes de producción.


## System Monitor — primera capa de métricas operativas

- El endpoint `GET /api/v1/system/hardware` ahora exige sesión de administrador; el inventario completo del VPS no queda expuesto a cuentas normales.
- Se incorporan carga media (1/5/15 minutos), tiempo de actividad, sensores térmicos disponibles y límites/uso de memoria y CPU de cgroups v1/v2 cuando el contenedor los expone.
- Las estimaciones del Hardware Advisor usan los límites de memoria y CPU del contenedor cuando se detectan, en lugar de asumir que el backend puede utilizar toda la RAM/CPU del host.
- Los endpoints de asesoramiento y simulación de hardware también quedan protegidos para administrador.
- No se accede al socket Docker, no se ejecutan comandos privilegiados y no se guarda un histórico de métricas.
- Límites conocidos: no se mide el porcentaje instantáneo de CPU, la VRAM no se detecta de forma fiable, la temperatura depende de sensores expuestos por el kernel y el disco representa el filesystem visible en `/`. Las cifras son métricas del entorno del backend, no necesariamente del host completo.
- Tests añadidos para cgroups, estimaciones conservadoras y protección admin. La validación CI de este commit debe completarse antes de considerar esta fase verificada.

- La vista Model Hub muestra ahora también carga media, uptime, límites/uso de cgroup y sensores térmicos disponibles; los campos no expuestos se presentan como no disponibles, sin inventar mediciones.


## Automation Center: programación puntual

- Añadido `scheduled_for` persistente a AutomationRun y migración Alembic `0014_automation_scheduling`.
- El worker solo recoge ejecuciones cuya hora ya ha llegado; las tareas y workflows normales sin fecha siguen ejecutándose inmediatamente.
- Las fechas deben incluir zona horaria, se normalizan a UTC y se limitan a un máximo de 90 días.
- La interfaz permite programar una ejecución puntual y muestra su fecha en el historial.
- Recurrencias, calendario, notificaciones y reintentos seguros aún no están implementados. Los despachos con resultado incierto no se reintentan automáticamente para evitar duplicar acciones en n8n.

## File Studio conectado al chat

- Las respuestas del asistente pueden exportarse desde el propio chat a PDF y DOCX.
- Si la respuesta contiene una tabla Markdown, se ofrece también exportación XLSX con celdas tratadas como texto para evitar inyección de fórmulas.
- Los archivos se crean en el espacio privado del usuario y se descargan mediante el endpoint autenticado de File Manager.
- El endpoint estructurado ya existía; esta fase conecta el chat a esa capacidad. La prueba real de navegador y el montaje de almacenamiento persistente en Coolify siguen pendientes.


## Centro de notificaciones privado

- Añadida tabla `user_notifications` y migración Alembic `0015_user_notifications`.
- API para consultar las últimas 50 notificaciones, marcar una como leída y marcar todas como leídas.
- Todas las consultas y actualizaciones se limitan al usuario autenticado; no se aceptan identificadores de usuario enviados por el cliente.
- El callback autenticado de n8n crea una notificación privada al terminar una automatización correctamente o con error.
- La campana de la interfaz abre el buzón y muestra el contador de pendientes.
- Las notificaciones no incluyen credenciales ni el contenido completo de las conversaciones. Aún faltan notificaciones de fallos anteriores al callback, preferencias por evento, retención y entrega push/email.


## Auditoría administrativa

- Añadida tabla append-only `audit_events` y migración Alembic `0016_audit_events`.
- Se registran creación y activación/desactivación de usuarios, cambios de permisos de modelos/proveedores, creación y actualización de workflows y cambios de grants de automatización.
- Cada evento guarda actor, usuario afectado cuando corresponde, acción, recurso, fecha y detalles no secretos. No se almacenan contraseñas, API keys, cookies ni tokens.
- Endpoint `GET /api/v1/admin/audit-events` limitado al administrador y devuelve los últimos 100 eventos.
- La interfaz de Administración muestra el registro.
- Es un registro de auditoría de aplicación, no un registro inmutable frente a un administrador de base de datos o un atacante con acceso al servidor. Para mayor garantía futura se necesita exportación remota/WORM y alertas de integridad.

- El worker también notifica fallos por workflow desactivado, usuario bloqueado, permiso revocado, bridge no configurado, error de despacho y recuperación tras reinicio; las notificaciones se crean dentro de la transacción de estado correspondiente.


## Dictado por voz — transparencia de privacidad

- El botón de micrófono existente utiliza Web Speech API del navegador para transcribir y escribir en el campo del chat.
- Esta implementación no garantiza procesamiento local: según navegador y sistema, el audio puede enviarse al servicio de reconocimiento del proveedor del navegador. La interfaz ahora lo advierte explícitamente.
- La sustitución por Whisper/faster-whisper autoalojado en CPU, con audio enviado únicamente al endpoint privado de ClourithAI y sin conservar grabaciones, queda como siguiente mejora de privacidad.


## Transcripción de voz local — servicio aislado

- Añadido endpoint autenticado `POST /api/v1/transcription` que exige sesión y CSRF, limita tamaño y formatos de audio y firma la petición interna con HMAC.
- Añadido servicio independiente `backend/Dockerfile.voice` basado en faster-whisper, configurado inicialmente para CPU, cuantización int8 y modelo tiny.
- El botón de micrófono ahora graba desde el navegador y envía el audio por HTTPS al Core; el Core lo reenvía al voice-worker por la red interna. El audio se procesa localmente en el VPS y el fichero temporal se elimina al terminar.
- La primera descarga del modelo Whisper se realiza desde Hugging Face y se almacena en un volumen `/models`; no se usa una API de transcripción de pago.
- El worker no expone puertos públicos y requiere un secreto HMAC compartido con Core.
- Pendiente: configurar el servicio y volumen en Coolify, primer pull del modelo, medir consumo/latencia en el VPS y validar navegadores reales. Hasta ese despliegue, el endpoint devolverá servicio no disponible si el voice-worker no está configurado/activo.


## Integration Hub — GitHub pull requests

- GitHub permite listar repositorios privados y públicos mediante credenciales personales cifradas y aisladas por usuario.
- Añadida creación de ramas desde una rama base existente y creación de pull requests, ambas con confirmación explícita, validación de repositorio/ramas, credencial personal del usuario y permisos de escritura concedidos por GitHub. La creación de ramas resuelve primero el SHA de la base y registra auditoría.
- La creación de ramas está conectada a la interfaz de usuario del Integration Hub y solicita confirmación explícita antes de actuar.
- La interfaz muestra la acción en cada repositorio y solicita ramas, título, descripción y confirmación antes de enviar.
- La operación queda registrada en el audit trail sin registrar secretos.
- No se crean ramas ni commits automáticamente. La API puede rechazar la operación si el token no tiene permiso `pull_requests: write`.


## Model Hub — verificación del tamaño antes de descargar

- Para referencias de la biblioteca oficial de Ollama, el backend consulta el manifest del registro fijo `registry.ollama.ai` y suma tamaños de configuración y capas; no confía en el número enviado por el navegador.
- Si no se puede obtener un tamaño verificable (por ejemplo, referencias Hugging Face/custom), el administrador debe confirmar expresamente la estimación introducida antes del preflight.
- La estimación se etiqueta como procedente del manifest oficial o como estimación manual confirmada. La evaluación de RAM/disco sigue siendo aproximada.
- El host del registro es constante, sin URLs arbitrarias, y los nombres de modelo se validan antes de construir la ruta.


## Collaboration Engine — consejo de tres modelos

- Añadido modo `council`: primer modelo redacta, segundo revisa y tercero sintetiza una respuesta final.
- Los tres modelos deben ser distintos, estar instalados y contar con permiso del usuario.
- Se ejecutan secuencialmente y se conserva la política de no cargar modelos grandes simultáneamente en el VPS actual.
- La interfaz permite seleccionar el tercer modelo y evita selecciones duplicadas.
- Tests verifican orden de ejecución, participantes y respuesta sintetizada.
- El planner multiagente con subtareas y workers especializados sigue siendo una fase posterior.


## Operaciones — backup y restore

- Añadidos `ops/backup.sh` y `ops/restore.sh` para dump PostgreSQL y volumen privado de archivos.
- Backup cifra con age cuando se configura `AGE_RECIPIENT`; las copias sin cifrar requieren la opción explícita `ALLOW_UNENCRYPTED_BACKUP=true`.
- Genera manifiesto y checksums SHA-256.
- Restore requiere `--confirm`, verifica checksums, rechaza rutas inseguras del archivo y exige un directorio de archivos vacío.
- Los scripts no detienen servicios ni hacen rollback automático. La restauración DB/archivos no es atómica; probar en staging desechable y mantener servicios parados.
- Pendiente: ejecutar backup/restore real en staging y documentar retención, almacenamiento remoto y recuperación ante pérdida del VPS.


## Integration Hub — commits de archivos GitHub

- Añadido endpoint autenticado para crear o actualizar archivos de texto en repositorios GitHub del usuario conectado.
- La operación valida owner/repo, rama y ruta; rechaza rutas absolutas, traversal, caracteres de control y nombres de directorio sensibles.
- Antes de actualizar un archivo existente, consulta su SHA actual y lo incluye en la operación de escritura; para archivos nuevos no envía SHA.
- El contenido se limita a 100.000 caracteres UTF-8 y se transmite codificado en Base64 mediante la API oficial de GitHub.
- Exige CSRF, credencial personal activa del propietario, grant del proveedor y confirmación explícita. No acepta URL de destino arbitraria.
- La auditoría registra repositorio, ruta, rama y SHA de commit, nunca el contenido completo ni el token.
- La interfaz permite crear/actualizar un archivo de texto desde la tarjeta de repositorio, con confirmación antes de escribir.
- Requiere que el token tenga permiso de escritura de contenidos. La CI debe validar la nueva ruta antes de considerar esta fase terminada; no se ha probado todavía contra un repositorio real de staging.


## Agent Hub — evaluación preliminar de repositorios

- Añadido endpoint de revisión preliminar limitado al administrador. Consulta metadatos públicos de repositorio, licencia declarada y última release de GitHub.
- Clasifica repositorios archivados/deshabilitados como bloqueados y señala licencias no declaradas, falta de actividad reciente o ausencia de releases.
- Devuelve una lista explícita de comprobaciones manuales para código, dependencias, SBOM, permisos, artefactos, secretos, sandbox y rollback.
- La interfaz administrativa permite solicitar esta evaluación desde cada tarjeta de agente.
- La evaluación es solo una clasificación de metadatos públicos; no escanea malware, no audita el código ni habilita instalación. installation_enabled permanece siempre en false.
- El SBOM CycloneDX 1.5 y la consulta OSV cubren versiones exactas detectadas en cuatro formatos de lockfile. La instalación aislada y el análisis estático profundo siguen pendientes.


## ClourithAI Core — control de calidad de evidencias de aprendizaje

- Añadido endpoint administrativo de calidad por ejecución de aprendizaje: cuenta observaciones revisadas, pendientes y rechazadas, diversidad de fuentes, medias de puntuación manual y grupos de duplicados exactos normalizados.
- Devuelve avisos cuando hay duplicados exactos, observaciones pendientes o diversidad de fuentes baja.
- El informe no marca hechos como verdaderos, no resuelve contradicciones semánticas y no promociona automáticamente observaciones a memoria. La revisión humana continúa siendo obligatoria.
- La ruta está protegida para administrador y cuenta con pruebas de duplicados y cobertura de revisión.

- La vista de Administración incluye ahora un listado de ejecuciones de aprendizaje y una acción para consultar el informe de calidad y sus avisos. La interfaz no marca ni aprueba conocimiento automáticamente.


## Projects & Tasks — tablero Kanban inicial

- La vista de detalle del proyecto presenta tareas en cinco columnas: por hacer, en curso, bloqueadas, terminadas y canceladas.
- Cada tarjeta muestra título, descripción, prioridad y fecha de vencimiento, y permite cambiar el estado mediante un selector conectado al endpoint privado de tareas.
- Se conserva el aislamiento por propietario y la validación CSRF del backend. La interfaz se adapta a pantallas estrechas mediante desplazamiento horizontal de columnas.
- Arrastrar y soltar, subtareas visuales, calendario y filtros avanzados siguen pendientes.

- El formulario de creación de tareas permite establecer prioridad (baja, normal, alta o urgente) y fecha límite; el tablero muestra ambos datos. Las fechas se envían como timestamps con zona horaria.


## Projects & Tasks — agenda de vencimientos

- Añadido endpoint privado de calendario que devuelve tareas con fecha límite de los proyectos propiedad del usuario autenticado, dentro de un intervalo con zona horaria y máximo de 366 días.
- La respuesta se limita a 500 eventos e incluye proyecto, tarea, estado, prioridad y vencimiento; la consulta nunca devuelve tareas de otras cuentas.
- La interfaz incorpora una vista Calendario/agenda con filtro de fechas y acceso al proyecto correspondiente. Se trata de una agenda de vencimientos, no todavía de un calendario mensual con arrastrar y soltar.

- El tablero Kanban permite crear subtareas desde cada tarjeta y muestra la tarea principal asociada. La API ya validaba la pertenencia al mismo proyecto y rechazaba ciclos; la interfaz ahora expone esa capacidad.


## Agent Hub — registro persistente de revisiones fijadas

- Añadida tabla `agent_reviews` y migración Alembic `0017_agent_reviews`, con unicidad por repositorio y SHA de commit.
- La revisión preliminar consulta el commit actual de la rama por defecto y devuelve su SHA verificado. Las decisiones administrativas se guardan ligadas a ese commit, no al nombre mutable de la rama.
- Nuevas rutas de administrador para guardar y consultar revisiones. Antes de guardar, el backend verifica que el SHA existe en el repositorio GitHub indicado. Las decisiones permitidas son pendiente, bloqueado y aprobado para sandbox.
- Cada decisión genera un evento de auditoría. La UI permite guardar notas y consultar el registro, con enlaces al commit fijado.
- **Aprobado para sandbox no significa aprobado para instalación**: no se clona ni ejecuta código, no se conceden permisos y `installation_enabled` permanece en `false`. El análisis SBOM/CVE, escaneo de código y worker aislado siguen pendientes.

- Añadido inventario preliminar de cadena de suministro para el árbol Git fijado por SHA: detecta manifiestos de dependencias, workflows CI y scripts de instalación/ejecución; avisa si el árbol GitHub está truncado. No clona ni ejecuta código y no afirma generar SBOM ni escanear CVE. El informe se muestra durante la revisión administrativa.


## Web Research — SearXNG configurable

- Añadido endpoint autenticado `GET /api/v1/research/search` y vista de investigación web en la interfaz.
- El backend consulta un SearXNG configurado por el administrador mediante `SEARXNG_BASE_URL`; no se usa una API de búsqueda de pago ni se envían credenciales de usuario al motor.
- Los resultados se normalizan, se eliminan etiquetas HTML de títulos y resúmenes y se descartan enlaces con esquemas inseguros, credenciales embebidas o hosts locales/IP privadas. Los enlaces se abren en una pestaña separada.
- Si SearXNG no está configurado, la API responde 503 de forma explícita. El endpoint no crea citas verificadas ni resume páginas completas; devuelve resultados y snippets para que el usuario abra las fuentes.
- Pendiente de staging: desplegar/configurar SearXNG en red privada, verificar disponibilidad, límites y política de privacidad del motor.


## Code Studio — plantillas descargables

- Añadido catálogo privado de plantillas y generación de proyectos ZIP para web estática HTML/CSS/JavaScript, API Python FastAPI y aplicación Python CLI.
- Los ZIP se guardan en el almacenamiento privado del usuario, respetan la cuota individual y se descargan mediante el endpoint de archivos con control de propietario.
- Las rutas dentro del ZIP son fijas y allowlisted; el nombre del proyecto se escapa en HTML. No se ejecutan scripts, no se instala dependencias y no se despliega código.
- Se complementa con workspace privado por proyecto, edición de archivos, import/export ZIP con validación y vista previa HTML estática aislada. Todavía no ejecuta código, no incluye terminal ni depuración.

- Se añade plantilla `ops/searxng/` con SearXNG y Redis sin puertos publicados, conectados a una red Docker privada compartida `clourithai-private`. El Core debe unirse a esa red y usar `SEARXNG_BASE_URL=http://searxng:8080`. La búsqueda usa Safe Search nivel 1.


## Automation Center — programaciones recurrentes

- Añadida tabla `automation_schedules` y migración `0018_automation_schedules` para programaciones duraderas por usuario.
- Un usuario puede crear una repetición con intervalo entre 15 minutos y 30 días, solo para workflows habilitados que no requieran confirmación en cada ejecución. La creación exige confirmación explícita, grant vigente y bridge n8n configurado.
- El worker materializa ejecuciones en la cola duradera, vuelve a comprobar usuario activo, workflow y permisos antes del despacho, y pausa la programación si la autorización deja de existir.
- Tras una interrupción larga, se crea una sola ejecución y se saltan intervalos perdidos para evitar ráfagas. Las programaciones pueden pausarse y reanudarse; cada cambio queda auditado.
- La UI permite crear repeticiones, consultar próxima ejecución y pausar/reanudar. Las ejecuciones siguen pasando por callback firmado para confirmar el resultado real de n8n.

- Code Studio añade también una plantilla inicial de videojuego 2D Godot 4 con proyecto, escena principal y script de movimiento del personaje. Se descarga como ZIP; no ejecuta el motor ni scripts.


## System Monitor — estado de servicios

- Añadido endpoint administrativo `/api/v1/system/services` que comprueba conectividad con la base de datos, Ollama, n8n, worker de voz y SearXNG configurado.
- La vista de hardware/modelos muestra disponibilidad, no configurado o no disponible. Las comprobaciones tienen timeout corto y no exponen credenciales ni respuestas completas de servicios.
- La disponibilidad HTTP no garantiza que un workflow, modelo o permiso concreto esté listo; la comprobación no sustituye pruebas funcionales.


### Agent Hub — inventario SBOM y consulta de vulnerabilidades

- El análisis administrativo ahora resuelve el SHA de árbol desde el commit fijado y consulta únicamente lockfiles permitidos dentro de ese commit.
- Extrae versiones exactas de `requirements.txt`, `package-lock.json`, `Cargo.lock` y `poetry.lock` cuando son parseables, con límites de tamaño y cantidad.
- Genera un SBOM CycloneDX 1.5 y consulta OSV en lote para esas versiones; muestra IDs de avisos y estado del servicio. No ejecuta scripts ni instala paquetes.
- Cobertura parcial: no detecta dependencias sin pin, todos los formatos, binarios, vulnerabilidades privadas o problemas de código. Un resultado sin alertas no equivale a aprobación de seguridad. La instalación continúa desactivada.


### Code Studio — workspace editable por proyecto

- Cada proyecto puede contener archivos de texto/código privados en base de datos, con rutas relativas, SHA-256, control de concurrencia optimista y aislamiento por propietario.
- Límites: 512 KiB por archivo, 10 MiB y 500 archivos por proyecto. Se bloquean rutas de traversal, el directorio `.git`, archivos `.env` y claves privadas. Los eventos guardan solo ruta y tamaño, no contenido.
- La UI permite crear, abrir, editar, guardar, eliminar y exportar el workspace completo como ZIP, además de importar archivos ZIP validados, sin ejecutar su contenido. La ejecución de código permanece desactivada; incluye vista previa HTML estática aislada con sandbox sin scripts, formularios ni red. Todavía no hay terminal ni preview ejecutable.

- Agent Hub añade análisis estático heurístico, de solo lectura y limitado a archivos fuente en un commit fijado. Busca patrones de ejecución dinámica, shell, socket Docker, TLS inseguro, secretos potenciales y permisos peligrosos; devuelve rutas/reglas/líneas sin incluir snippets. Puede producir falsos positivos y negativos, no sustituye CodeQL/Semgrep/auditoría, no ejecuta código y no habilita instalación.


### Projects & Tasks — arrastrar y soltar en Kanban

- Las tarjetas de tarea se pueden arrastrar entre las columnas Por hacer, En curso, Bloqueadas, Terminadas y Canceladas. El drop envía un PATCH al endpoint existente, que vuelve a validar propiedad, CSRF y estado permitido; la UI recarga el tablero tras guardar.
- El selector de estado permanece disponible como alternativa accesible y para dispositivos que no ofrecen drag-and-drop.


### Projects & Tasks — calendario mensual

- La vista de calendario muestra una cuadrícula mensual de lunes a domingo, con eventos por fecha, prioridad y acceso al proyecto. Los controles anterior/siguiente ajustan el intervalo consultado al mes seleccionado; se mantiene también la agenda de detalle y el filtro de fechas.
- Los eventos siguen procediendo del endpoint privado de calendario y respetan el límite de 500 tareas por consulta.


### Projects & Tasks — actividad reciente

- Nuevo endpoint privado de actividad por proyecto, limitado a 100 eventos y ordenado por fecha. Solo el propietario del proyecto puede consultarlo.
- La vista de proyecto muestra creación/edición/archivo de proyecto, cambios de tareas y operaciones de workspace, con detalles mínimos y sin guardar el contenido de los archivos.


## Compatibilidad de modelos locales Qwen4 y variantes abliterated

- El Model Hub acepta referencias Ollama con namespace y tag, por ejemplo `huihui_ai/Qwen4-abliterated:35b-a3b-UD-Q4_K_M`, `Duggles/qwen4-35b-uncensored` y `eriktonon/qwen4-uncensored:35b-a3b`; no existe una lista cerrada por familia.
- El backend comprueba `GET /api/version` antes de descargar referencias Qwen4 y exige Ollama `0.40.21` o posterior. Si no puede verificarlo o la versión es anterior, detiene el proceso antes de iniciar la descarga. Otras familias no quedan sujetas a este requisito específico.
- Las variantes GGUF alojadas en Hugging Face pueden requerir una referencia `hf.co/...`, compatibilidad del runtime y confirmación de tamaño por parte del administrador cuando el registro no publique un manifiesto Ollama verificable.
- La compatibilidad del protocolo no implica que cualquier modelo quepa en cualquier servidor. El preflight de RAM, disco, contexto y CPU sigue siendo obligatorio.
- El VPS actual, según el inventario conocido (aprox. 24 GB RAM, 8 vCPU y sin GPU NVIDIA), no tiene memoria suficiente para las variantes Qwen4 35B-A3B Q4_K_M de unos 36–40 GB; el sistema debe marcarlas como no recomendadas y no iniciar su descarga. La variante de menor cuantización tampoco debe considerarse viable sin medición real de memoria y prueba aislada.
- La rama de desarrollo no actualiza automáticamente la instalación Ollama de producción. Antes de probar Qwen4 en staging, actualizar el runtime aislado a una versión compatible y comprobar inventario, inferencia, visión y llamadas a herramientas con un modelo pequeño de referencia.

## Validación reciente — Model Hub y compatibilidad Qwen4

- CI 53151229211 (commit 244e2036): completado correctamente. Corrige el parseo semántico de la versión de Ollama y valida el requisito mínimo de Qwen4.
- CI 53151257778 (commit 118cc8d7): completado correctamente. Documentación del Model Hub alineada con la implementación.
- CI 53151294399 (commit cb934857): completado correctamente. Añade una prueba que bloquea la descarga de Qwen4 35B en un entorno de 24 GiB de RAM cuando la evaluación de hardware lo clasifica como no recomendable.
- El backend acepta referencias con namespace para modelos Ollama y referencias hf.co/... compatibles con el formato de importación de Ollama. La búsqueda en Hugging Face es solo descubrimiento: no garantiza que un repositorio sea ejecutable ni que su licencia permita cualquier uso. Los repositorios HF sin manifiesto OCI requieren tamaño estimado confirmado por el administrador antes de iniciar la descarga.
- La compatibilidad con Qwen4 y variantes abliterated queda cubierta por validación de referencia y preflight de runtime; no equivale a haber descargado o ejecutado cada variante. No se ha actualizado Ollama ni instalado ningún modelo en producción.

## Qwen4 en el VPS actual — evaluación CPU/GGUF

- Investigación actualizada a 2027-01-01: el único modelo Qwen4 de pesos abiertos confirmado en el catálogo oficial es Qwen4-35B-A3B; Qwen4-Max es cerrado/servido como API. No se ha encontrado una variante oficial pequeña 3B/7B que pueda descargarse localmente.
- Se documenta una posible vía experimental para el VPS de 24 GB RAM y 8 vCPU sin GPU: llama.cpp con GGUF de baja cuantización y tabla n-gram en SSD mediante lazy loading/mmap. IQ2_S/IQ2_XS_S son el primer candidato de memoria; IQ3_XXS puede rozar el límite de RAM disponible; Q4 y el paquete Ollama estándar de ~37 GB quedan descartados para el hardware actual.
- Documento de evaluación: `docs/QWEN4-CPU-24GB-PLAN.md`.
- No se ha descargado ningún modelo ni cambiado el runtime de producción. La integración futura debe añadir llama.cpp como proveedor opcional, conservar Ollama y mantener los permisos de Model Manager.
- Estado: hipótesis técnica documentada; pendiente prueba aislada de carga, medición de RAM, velocidad CPU, chat y tool-calling. No marcar como compatible hasta superar esas pruebas.

## Automation Center — concurrencia PostgreSQL

- Añadida prueba de integración con PostgreSQL 16 que lanza dos workers simultáneamente y verifica que reclaman dos ejecuciones diferentes, sin duplicados, y que ambas se despachan en paralelo.
- CI 53151989463 y 53151997899 completadas correctamente, incluidas las pruebas generales, la prueba PostgreSQL de límites de modelos y la nueva prueba PostgreSQL de concurrencia de automatizaciones.
- Esto valida el mecanismo de reclamación concurrente en PostgreSQL; no sustituye la prueba de n8n real en staging ni habilita todavía escalado de workers en producción.


## Voice Worker — instalación de modelos controlada por administrador

- Corregido un comportamiento importante: faster-whisper ya no recibe un nombre de modelo remoto (por ejemplo, tiny) que pudiera provocar una descarga automática al primer dictado de cualquier usuario.
- El worker solo carga un directorio local configurado mediante VOICE_MODEL_PATH (por defecto /models/<VOICE_MODEL_SIZE>). Si el modelo no está provisionado, rechaza la carga; /healthz informa model_installed=false y la API indica model_not_installed.
- Añadidas pruebas que verifican que un modelo ausente no se descarga y que, cuando existe, el worker carga exactamente la ruta local provisionada.
- La provisión/actualización del modelo debe realizarla el administrador mediante el volumen privado del worker. La ruta no se expone a usuarios y el audio temporal sigue eliminándose tras la transcripción.



## Security audit — Agent Hub, private storage and GitHub integration

- Agent Hub now imports asyncio for bounded concurrent source-file retrieval during static analysis; the full Python test suite passed in CI for that fix.
- GitHub Contents API data consumed by Agent Hub dependency and static scans is now strictly base64-decoded, with encoded-size checks before decoding and decoded-size caps. Malformed or oversized file contents are skipped rather than being permissively decoded or buffered.
- Added tests for valid, malformed, oversized and unsupported GitHub content encodings.
- Private storage tests now cover path traversal and symlink escapes outside the configured storage root.
- GitHub pull-request creation now validates repository identifiers and branch refs, including fork-owner syntax, before making external requests. Tests cover traversal-like branch names and invalid repository URLs.
- CI runs for these latest changes were still in progress at the time of this documentation update; do not treat them as passed until GitHub Actions reports completed/success.
- No production services, VPS configuration or main branch were changed.



## Agent Hub — execution boundary verified

- Audit of `backend/app/agents.py` confirms that the current Agent Hub performs repository metadata review, immutable-commit verification, bounded supply-chain inventory, OSV lookups and heuristic static scanning only.
- Saving an administrator decision of `approved_for_sandbox` is a review record, not an installation or execution grant. The API response and review listings explicitly keep `installation_enabled=false`; the audit record records the decision.
- No agent runner, subprocess execution, Docker socket integration or sandbox launch path is currently implemented in Agent Hub. This is intentional: third-party agent code must not execute inside the Core API or worker containers.
- A future sandbox runner remains a separate module and must use isolated disposable execution, non-root identity, no host mounts or Docker socket, no production secrets, restricted egress, CPU/RAM/time/disk quotas, immutable commit pinning, administrator approval and teardown verification before it can be enabled.
- Current status: static review and security metadata only; agent installation and execution are not yet implemented.



## Automation callback idempotency hardening

- Signed n8n completion callbacks now lock the target automation run row with a database `FOR UPDATE` before checking terminal state and writing the result.
- This serializes concurrent valid callback deliveries on PostgreSQL, preventing two simultaneous callbacks from both observing a non-terminal run and creating duplicate completion notifications.
- Added a replay test: submitting the same valid callback after completion returns the terminal result without creating a second notification.
- CI for the callback-lock and replay-test commits must be checked to completion before treating this change as verified.



## Agent Hub bounded GitHub tree inspection

- Supply-chain inventory, lockfile/SBOM scanning and static source scanning now reject malformed Git tree payloads and trees above 50,000 entries before processing them.
- This caps local inventory and candidate-selection work on unusually large repositories; truncated GitHub trees remain explicitly rejected for scans that would otherwise claim completeness.
- Added tests for malformed tree payloads, over-limit trees and filtering non-object entries.
- CI must complete successfully before this hardening is considered verified.


### Recurring automation schedule guardrails
- Recurring schedules are capped at 20 active schedules per account.
- Creation and reactivation both enforce the cap; the account row is locked before counting active schedules so concurrent PostgreSQL requests cannot exceed the limit.
- Accounts are re-checked for active status, and non-admin users must retain an explicit automation grant.
- CI coverage includes the account cap and reactivation-above-cap rejection. Worker recovery uses PostgreSQL `FOR UPDATE SKIP LOCKED` so it does not overwrite a run currently locked by a completion callback. Callback-before-webhook-response ordering has a dedicated regression test.

- Automation idempotency keys are now bound to the original request shape: workflow, input, scheduled time, and (for task runs) owning task. Reusing a key for a different request returns HTTP 409 instead of silently returning an unrelated run. UTC normalization handles SQLite's naive datetime round-trip in tests and PostgreSQL's timezone-aware values.

### Integration credential protection
- GitHub credentials are encrypted with AES-256-GCM and authenticated additional data binds each ciphertext to its owning user ID and provider. A credential cannot be decrypted in another user's context; revoked credentials are rejected. Integration access is rechecked against the user's provider grant on each use, and write operations require explicit confirmation and are audit-logged.

### Model Hub download lifecycle
- Pull-job state transitions are conditional and atomic: a late cancellation cannot overwrite a completed job, and a late completion cannot overwrite a cancellation already accepted. Job creation/task registration and cancellation are serialized in-process to avoid cancelling a queued job before its worker task exists. Regression tests cover conflicting terminal transitions.

### Voice request admission
- The local voice worker validates the shared-secret configuration, request timestamp freshness, audio extension, and language code before reading the audio stream. The body is still read incrementally with a hard size cap, authenticated with HMAC-SHA256, processed locally, and removed from its temporary file after transcription. Regression coverage verifies expired requests are rejected before model inference.

### Private knowledge index replacement
- Semantic reindexing now locks the authenticated owner's user row for the duration of index replacement on PostgreSQL. This serializes concurrent reindex requests for one account and prevents duplicate embedding inserts or partial replacement races; all delete/insert operations remain scoped to that owner. A regression test verifies reindexing one account leaves another account's vectors untouched.

### Collaboration model attribution
- Planner mode persists the assistant response against the actual integrator/advisor model, not the worker model. This keeps conversation history and model attribution aligned with the model that generated the final response; a regression test checks the stored assistant message.

- Planner output is normalized for whitespace and duplicate tasks (case-insensitive) are rejected before worker calls, preventing the planner from wasting model execution on repeated subtasks. A regression test covers normalized duplicates.


## Historial privado de conversaciones

- Añadidos endpoints autenticados para listar las conversaciones recientes del usuario y recuperar hasta 200 mensajes por conversación.
- Ambas consultas verifican propiedad en el servidor; una conversación de otra cuenta se responde como 404. La lista se limita a 100 conversaciones y devuelve título derivado del primer mensaje de usuario y una vista previa del último mensaje.
- La barra lateral de chat sustituye las entradas de ejemplo por el historial real, permite reabrir conversaciones y marca la conversación activa. La selección se mantiene por cuenta en `sessionStorage`.
- El endpoint de colaboración guarda los mensajes de usuario y asistente con atribución de modelo y orden cronológico. No se exponen mensajes de sistema ni contenido de otras cuentas.
- Cobertura de regresión: aislamiento entre dos usuarios, límites de consulta, historial ordenado y rechazo de IDs ajenos. El historial es paginado por límite, no ofrece aún búsqueda ni eliminación individual de conversaciones.

## Multi-agent context budget

- The collaboration endpoint caps serialized recent conversation history at 16,000 characters before adding the current request and retrieved private knowledge context. When the history exceeds the cap, the oldest portion is omitted and the most recent content is retained.
- Invalid or non-user/assistant history entries are ignored when building the prompt. Automated tests cover the size cap, preservation of recent messages and role filtering.
- This bounds one source of prompt growth; the current request, retrieved RAG excerpts and model outputs retain their own independent limits.


### Agent Hub — bounded static scan output
- Static source scans now cap findings at 500 and mark the report as partial when that cap truncates results. The endpoint avoids accumulating an unbounded findings list from highly repetitive or adversarial source files; no source snippets are returned.
- A regression test verifies the helper stops at the configured finding limit.


### Automation — missing callback deadline
- The worker periodically expires runs still marked `running` after the configurable `AUTOMATION_CALLBACK_TIMEOUT_SECONDS` window (default 3600 seconds, bounded to 60–86400 seconds). This prevents workflows that never call back from remaining active forever.
- Expiry records `callback_timeout`, updates the linked task run, and emits one failure notification. Row locking and terminal-state filtering make repeated sweeps idempotent and avoid racing a completion callback.

### Provider credential audit trail — 2027-01-01

- La creación y revocación de credenciales personales registra eventos `credential.created` y `credential.revoked` en la auditoría administrativa, vinculados al ID de credencial.
- Los metadatos de auditoría contienen únicamente proveedor y etiqueta; nunca incluyen la clave, el ciphertext ni el nonce.
- La creación exige una concesión explícita del proveedor para cuentas normales. La integración GitHub vuelve a comprobar la concesión y el estado de la credencial en cada operación; revocar cualquiera de ambos bloquea el uso posterior.
- La prueba de autenticación verifica denegación por defecto, cifrado autenticado ligado a usuario/proveedor, aislamiento entre cuentas, revocación y ausencia de secretos en auditoría. La prueba de Integration Hub verifica también que revocar el grant invalida una conexión existente.
- La corrección más reciente fuerza el `flush` de la credencial antes de crear el evento para garantizar que el ID generado por la base de datos queda asociado al evento de alta.
- La inferencia del backend sigue siendo local mediante Ollama. No existe aún una ruta de inferencia API de pago con medición de consumo; `budget_limit_micros` continúa siendo metadato y no debe presentarse como una cuota efectiva.


### Automation delivery and cancellation safety — 2027-01-01

- Documented the external-delivery contract in `docs/architecture/automation-delivery-semantics.md`: webhook 2xx is acceptance, callback is completion, and ambiguous network outcomes must not be blindly retried.
- Queued cancellation and worker claims serialize on the same database row. A cancellation accepted before a worker claim removes the run from the worker's queued selection; once the run is `dispatching`, cancellation returns HTTP 409 rather than claiming the external workflow was stopped.
- Added regression coverage for cancellation of a queued run (worker does not dispatch it) and rejection of cancellation for a dispatching run.
- Automatic retries and remote n8n cancellation remain disabled until receiver-side idempotency and an authenticated remote-stop protocol are proven in disposable staging.


- Se añadió una prueba PostgreSQL específica de carrera cancelación/despacho: mantiene bloqueada la fila desde el worker, inicia la cancelación en otra sesión y verifica que, al liberar el bloqueo, la petición observa `dispatching` y no cambia el estado. La ejecución CI 53161476730 ya superó pytest y la verificación PostgreSQL; la construcción completa de contenedores sigue en curso.


### Automation Center — seguimiento de ejecuciones

- La lista de ejecuciones presenta estados comprensibles en español para confirmación, cola, despacho a n8n, ejecución, finalización, fallo y cancelación.
- Muestra la duración desde `started_at` cuando existe y explica que una ejecución `running` permanece pendiente del callback firmado de n8n.
- La vista sigue consultando las ejecuciones cada cinco segundos mientras está abierta, por lo que refleja callbacks y cambios de estado sin actualización manual.
- El progreso interno se muestra únicamente cuando llega un evento HMAC válido desde n8n: etapa, porcentaje opcional (0–99) y barra accesible. Si no llegan eventos, se conserva el estado y la duración sin estimar porcentajes.

### Automation Center — eventos de progreso firmados

- Añadido `POST /api/v1/automation-progress/{run_id}` para recibir etapas de n8n autenticadas con HMAC-SHA256, timestamp de cinco minutos y firma ligada al ID de ejecución y al cuerpo canónico.
- Los eventos requieren secuencia estrictamente creciente; se rechazan replays, eventos fuera de orden, porcentajes descendentes, porcentajes fuera de 0–99 y ejecuciones que ya no están en `running`.
- Se persiste únicamente la última etapa, porcentaje opcional (0–99) y secuencia; el 100 % queda reservado al callback terminal de éxito, evitando un historial ilimitado. La interfaz solo muestra porcentaje cuando n8n lo envía; no lo calcula a partir del tiempo transcurrido.
- La finalización sigue dependiendo del callback firmado terminal; el éxito fija el porcentaje mostrado en 100 %. Las automatizaciones que no emitan eventos conservan el indicador honesto de estado/duración.
- CI ha validado la migración, la ruta, las pruebas de firma/replay/monotonicidad y los builds en la rama de desarrollo. Sigue pendiente conectar un workflow real de n8n en staging; no se ha modificado producción.


## Agent Hub — hardening de límites y resultados parciales (2027-01-01)

- La lectura del árbol GitHub en los análisis de dependencias y estático usa streaming y un límite de 8 MB descomprimidos antes de parsear JSON. La estructura JSON se limita a 100 niveles y 500.000 nodos; el árbol se limita además a 50.000 entradas y se rechazan envelopes malformados.
- Las respuestas GitHub Contents API se leen en streaming con límites previos de 1,5 MB para lockfiles y 400 KB para fuentes; los contenidos decodificados se limitan a 1 MB y 256 KB respectivamente. Se inspeccionan como máximo ocho lockfiles y veinte fuentes; el análisis de fuentes conserva su presupuesto global de 4 MB y 500 hallazgos.
- La consulta OSV tiene un máximo de 200 versiones exactas por lote y 2 MB de respuesta descomprimida, además de límites estructurales JSON. Registros vulnerables inválidos y listas `vulns` nulas producen estado parcial; el frontend conserva los hallazgos parciales. Un análisis estático parcial sin hallazgos ya no se etiqueta como riesgo bajo, sino como no evaluado.
- Estas mejoras son límites de disponibilidad y tratamiento honesto de resultados; no convierten el análisis heurístico en auditoría completa ni habilitan instalación.
- CI: ejecución `53169939112` (commit `a835ce0`) completada con `success`. Pasaron la suite backend completa, pruebas PostgreSQL de concurrencia de modelos y workers, migraciones Alembic, validación JavaScript, scripts de backup/restore, configuración Compose de SearXNG, builds de Core API, worker de automatización, worker de voz y frontend, y validación de Nginx. Incluye las comprobaciones de profundidad JSON, árbol GitHub, clasificación de análisis parcial y lectura acotada de Contents API. Sigue siendo CI automatizado: no sustituye pruebas de staging ni una auditoría de seguridad.


## Integration Hub — límite de respuestas GitHub (2027-01-01)

- Las lecturas de perfil y repositorios GitHub ahora consumen JSON mediante streaming, con presupuesto máximo de 2 MB descomprimidos antes de parsear. Se rechazan `Content-Length` excesivos o inválidos, cuerpos que exceden el límite y JSON malformado; los errores no contienen credenciales.
- Se añadieron pruebas para respuesta válida, tamaño declarado excesivo y JSON inválido. La lectura sigue limitada a endpoints fijos y sin redirecciones; no se convierte en un proxy HTTP genérico.
- Pendiente CI de los commits `f88a3feb` y `f997de56`, además de una prueba de staging con token real y permisos mínimos.


## Límites de respuesta en servicios externos y runtime local (2027-01-01)

- Integration Hub: lectura GitHub por streaming con 2 MB descomprimidos y límites JSON de 100 niveles/100.000 nodos. Incluye respuesta válida, tamaño declarado excesivo, JSON inválido y cuerpo realmente transmitido por encima del límite.
- Web Research: respuestas SearXNG por streaming con 2 MB descomprimidos y límites JSON de 100 niveles/100.000 nodos. Se conservan filtros de URL, normalización de texto y aviso de contenido externo no confiable.
- Model Hub: manifiestos oficiales Ollama usados para estimar tamaño se leen por streaming con límite de 1 MB antes de parsear; un manifiesto no verificable no autoriza automáticamente la descarga y se mantiene la confirmación explícita de estimación.
- CI: Web Research estructural y el flujo de streaming de SearXNG ya tienen ejecuciones satisfactorias. Las ejecuciones más recientes para los límites de cuerpo transmitido en GitHub/SearXNG, la estructura JSON GitHub y el manifiesto Ollama están en curso; no se consideran completadas hasta `success`.


### Model Hub — estructura de manifiestos Ollama

- Además del límite de 1 MB de respuesta descomprimida, los manifiestos OCI se limitan a 100 niveles y 50.000 nodos JSON antes de extraer tamaños de capas.
- Se añadieron pruebas unitarias para el presupuesto de profundidad y de nodos. La ejecución inicial del cambio de streaming falló porque precedía al commit que adapta los clientes HTTP simulados; la adaptación está en CI por separado. La nueva protección estructural también requiere su ejecución CI.


### Model Hub — catálogo remoto y eventos de descarga acotados

- La búsqueda de modelos en Hugging Face ahora desactiva redirecciones, consume JSON por streaming con límite de 2 MB, limita la estructura a 100 niveles/50.000 nodos y normaliza como máximo los 50 resultados solicitados. Sigue siendo descubrimiento de metadatos: no confirma compatibilidad Ollama ni inicia descargas.
- Los eventos NDJSON del pull de Ollama se procesan desde fragmentos de bytes y cada línea tiene un máximo de 65.536 bytes. Se reensamblan eventos fragmentados; una línea excesiva falla la operación en lugar de acumular memoria sin límite.
- Se añadieron pruebas para respuestas Hugging Face válidas, excesivas, malformadas y anidadas, y para eventos Ollama fragmentados y excesivos. CI pendiente.


### Automation Center — respuesta de aceptación n8n acotada

- El worker envía el webhook n8n por streaming y descarta el cuerpo de respuesta; solo utiliza el código HTTP para distinguir aceptación/rechazo. Se mantiene la semántica 2xx=aceptado, callback firmado=finalizado.
- Se adaptó la prueba de integración para simular el context manager de streaming y conservar la prueba de callback rápido que llega antes de la respuesta HTTP inicial. CI pendiente.


### Verificación CI — Model Hub y descarga Ollama (2027-01-01)

- La ejecución `53171839693` sobre el commit `d5ffffd6` terminó `completed/success`: suite backend, verificaciones PostgreSQL, validaciones de configuración y builds incluidos en el workflow.
- Quedaron validados el límite estructural de manifiestos, la búsqueda remota Hugging Face, el lector NDJSON de eventos Ollama (incluidos límites de línea y fragmentación) y los contadores de progreso.
- Las ejecuciones posteriores para el flujo n8n por streaming y la gestión de errores de JSON extremo siguen en curso; se registran por separado y no se atribuye su éxito antes de que finalicen.


### Model Hub — respuestas del runtime Ollama acotadas

- Las lecturas locales `/api/version`, `/api/tags` y `/api/show` se han pasado a streaming con límites descomprimidos de 64 KB, 2 MB y 1 MB, respectivamente.
- Se valida la estructura JSON con máximo de 100 niveles y 50.000 nodos; el inventario se limita a 5.000 entradas. La comprobación de compatibilidad Qwen4 usa ahora la misma ruta acotada.
- Las pruebas cubren metadatos válidos, tamaño declarado excesivo, JSON inválido, estructura demasiado profunda y cuerpo transmitido excesivo. CI `53172744469` y `53172769744` completada con `success`; la suite Model Hub también quedó registrada en `53172228724` (`success`).


### Agent Hub — metadatos GitHub acotados

- La revisión de repositorios y la lista curada ahora consumen metadatos de GitHub mediante streaming, con redirecciones desactivadas y un presupuesto de 1 MB por respuesta. Se aplican los límites JSON comunes antes de normalizar.
- Las respuestas inválidas, excesivas o malformadas se presentan como metadatos no disponibles y no pueden habilitar instalación ni ejecución. Se amplió la prueba del lector para rechazar `Content-Length` negativo.
- CI `53172744469` y `53172769744` completada con `success`, incluyendo la corrección del import de prueba que había provocado un fallo transitorio.


### Integration Hub — respuestas de escritura GitHub acotadas

- La creación de ramas, los commits de archivos y la apertura de pull requests usan streaming para las respuestas exitosas, con límite de 256 KB descomprimidos, 50 niveles y 20.000 nodos JSON. Las consultas previas de rama base y SHA de archivo también se leen con el mismo límite.
- Se mantiene el comportamiento de resultado remoto incierto: ante fallos de red después de iniciar la escritura no se reintenta a ciegas; la operación queda marcada para reconciliación.
- Añadida prueba con transporte HTTP simulado para respuesta válida y cuerpo excesivo. CI `53173863612` (código), `53173883727` (pruebas), `53173898731` (documentación) y `53173903364` (estado) completada con `success`.


### Integration Hub — validación de respuestas de escritura

- Las respuestas exitosas de commits validan la forma del objeto, los SHA de commit/contenido y el host HTTPS de la URL.
- Las respuestas de pull requests validan número, título, URL, estado y tipo booleano de borrador. La resolución de rama base también rechaza estructuras malformadas sin provocar excepciones internas.
- Añadidas pruebas de payloads 2xx malformados. CI `53173883727` (pruebas), `53173898731` (documentación) y `53173903364` (estado) completada con `success`.


### Automation Center — entrega n8n de resultado incierto

- Un timeout, error de transporte, respuesta HTTP 5xx o excepción inesperada durante el despacho ya no se registra como fallo terminal: no demuestra que n8n no haya aceptado la ejecución. Los rechazos HTTP no-5xx y los errores de validación/configuración previos al envío sí se consideran fallos explícitos.
- La ejecución conserva estado `running`, registra `n8n_delivery_uncertain` y sigue admitiendo el callback HMAC de finalización. Si no llega, el vencimiento normal aplica `callback_timeout`. Los workers reiniciados recuperan también los despachos interrumpidos como inciertos y callback-elegibles, iniciando el plazo de callback al recuperarlos si aún no había hora de inicio. Las excepciones inesperadas durante el despacho también conservan ese estado incierto; no se emite notificación terminal hasta el callback o el vencimiento.
- Los despachos interrumpidos que siguen en `dispatching` tras reiniciar el worker también se recuperan como `running` con `n8n_delivery_uncertain`, sin notificación de fallo prematura y conservando la posibilidad de callback tardío.
- Añadidas pruebas de regresión para fallo de transporte ambiguo, respuesta HTTP 5xx, excepción inesperada y recuperación tras reinicio. CI `53174563645` completada con `success`, incluyendo pytest, concurrencia PostgreSQL, rutas privadas, migraciones y builds de Core API, worker, voz, frontend y Nginx. La actualización documental y de estado quedó validada de nuevo en CI `53174851559` (`success`).


### API principal — inventario Ollama acotado

- Las rutas /api/v1/models, /api/v1/chat y /readyz leen /api/tags con streaming y un límite de 2 MB descomprimidos, sin seguir redirecciones.
- Se rechazan inventarios con más de 5.000 modelos o entradas sin nombre válido (cadena no vacía, máximo 200 caracteres). Las respuestas inválidas o excesivas producen un error controlado y no se parsean sin límite.
- Las pruebas de autenticación/modelos se adaptaron al transporte streaming y se añadió cobertura para tamaño declarado excesivo, cuerpo transmitido excesivo y entradas malformadas. La suite completa de pytest, las comprobaciones PostgreSQL de concurrencia y los builds de Core API, worker, voz y frontend han pasado en CI `53174795198` (`success`).


### API principal — límite global de cuerpos HTTP

- Añadido middleware ASGI puro con presupuesto general de 32 MiB para cuerpos HTTP y una excepción de 105 MiB únicamente para `POST /api/v1/files`, que conserva el máximo de carga de archivo de 100 MiB más el encapsulado multipart. Rechaza `Content-Length` declarado excesivo antes de ejecutar la ruta y aplica un segundo límite contando los fragmentos recibidos, también para cuerpos sin longitud declarada; devuelve 413 al excederlo.
- Las conexiones no HTTP pasan sin cambios. Añadidas pruebas para longitud declarada excesiva, cuerpo transmitido por encima del límite, cuerpo válido y scope WebSocket.
- La suite completa de pytest, las comprobaciones PostgreSQL de concurrencia, rutas privadas, migraciones y validaciones de frontend/backup han pasado en CI `53175043790`; los builds de contenedores seguían en curso al registrar este estado.

### Base de conocimiento privada — respuestas de embeddings Ollama acotadas

- Las respuestas de `/api/embed` ahora se consumen mediante streaming con un máximo de 8 MB descomprimidos; la ruta de compatibilidad `/api/embeddings` y el inventario `/api/tags` usado por RAG quedan limitados a 1 MB.
- El lector JSON permite presupuestos estructurales configurables. Para lotes RAG usa hasta 300.000 nodos, suficiente para 16 vectores de hasta 16.384 dimensiones, sin relajar el presupuesto predeterminado de otros metadatos Ollama.
- Se añadieron pruebas de respuestas transmitidas excesivas y del lote de máxima dimensionalidad admitida. CI `53175553520` (implementación), `53175567377` (pruebas), `53175590240` (documentación inicial), `53175645476`, `53175653348`, `53175660875` y `53175669925` (ajustes y dimensionalidad máxima) completadas con `success`. La ejecución de registro final `53175706905` ya pasó pytest y continúa en la fase de build de contenedores.

### Projects & Tasks — endurecimiento de importación ZIP

- Se amplió la cobertura del workspace privado para comprobar que las importaciones ZIP con ratios de compresión sospechosos se rechazan antes de extraer contenido, y que las rutas Windows/UNC y nombres de archivos sensibles siguen bloqueados.
- Se mantienen los límites existentes de 10 MiB comprimidos y descomprimidos, 512 KiB por archivo, 500 archivos por workspace, y la prohibición de enlaces simbólicos, archivos especiales, entradas cifradas y colisiones de rutas.
- La ejecución CI `53175804750` ha completado pytest con `success`; siguen en curso las comprobaciones PostgreSQL y builds de contenedores. La documentación de esta ampliación (`53175850482`) también está en curso.

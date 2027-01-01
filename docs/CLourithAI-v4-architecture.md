# ClourithAI v4 — Arquitectura objetivo

Estado: diseño inicial, no desplegado. Esta rama no modifica `main` ni los servicios activos del VPS.

- [Multi-Agent Collaboration Engine](MULTI-AGENT-COLLABORATION-ENGINE.md) — colaboración, debate y verificación entre modelos.
- [Runbook de staging](V4-STAGING-DEPLOYMENT-RUNBOOK.md) — despliegue aislado, validaciones y criterios de promoción.

## 1. Objetivo

Convertir ClourithAI en una plataforma modular de IA autoalojada, ampliable por componentes, con prioridad a modelos locales y sin APIs de pago por defecto. La interfaz actual seguirá siendo la puerta de entrada; el sistema nuevo se desarrollará y probará aparte antes de sustituir nada.

## 2. Principios de producto

- Local-first: Ollama y servicios propios como primera opción.
- Coste controlado: proveedores externos opcionales, desactivados por defecto.
- Modularidad: un backend coordinador y servicios/subflujos especializados; evitar un workflow n8n monolítico.
- Memoria propia: separar memoria de conversación, memoria de usuario/proyecto y base documental.
- Aprendizaje verificable: recopilar, comparar y evaluar salidas de modelos; conservar procedencia, versión, fecha y evaluación.
- Ampliación progresiva: inventario de hardware y capacidades detectadas en tiempo de ejecución.
- Multiusuario: cuentas independientes para administrador, familiares y amigos; chats, memorias, proyectos y archivos privados por propietario.
- Control administrativo: el administrador puede crear, bloquear y desbloquear cuentas, revocar sesiones y definir permisos individuales.
- Control de modelos: permisos separados para modelos locales, APIs/modelos de pago y proveedores con cuotas; acceso externo denegado por defecto.
- Seguridad operativa: conocimientos de doble uso pueden estudiarse y probarse en laboratorios propios y aislados; acciones con impacto real, acceso a secretos, borrado, cambios de infraestructura o interacción con terceros requieren permisos y límites explícitos.
- No ejecutar automáticamente código o instrucciones procedentes de modelos, repositorios o documentos no confiables.

## 3. Arquitectura lógica

```text
Web ClourithAI
   |
   v
API Gateway / Auth / Session
   |
   v
ClourithAI Core (orquestador)
   |---- AI Router ---- Ollama / modelos locales / proveedores opcionales
   |---- Collaboration Engine ---- planners, workers, peer review, debate y síntesis
   |---- Agent Hub ---- Hermes y agentes revisados
   |---- Memory Service ---- PostgreSQL + pgvector (o alternativa compatible)
   |---- Knowledge / RAG ---- documentos, fuentes y citas
   |---- Learning Pipeline ---- evaluación, deduplicación, procedencia y datasets
   |---- Tool Gateway ---- herramientas con permisos y auditoría
   |---- Automation Bridge ---- n8n
   |---- Project & Task Service
   |---- File Service
   |---- Hardware Advisor
   |---- Observability / Audit
   |
   +---- Isolated Lab (contenedores efímeros, red restringida, cuotas)
```

La web no debe llamar directamente a Ollama, n8n ni a servicios internos. Toda llamada pasa por la API autenticada para centralizar permisos, límites, sesiones y registros. Cada petición se autoriza contra la cuenta activa; los IDs de sesión no sustituyen la comprobación de propietario. El bloqueo de una cuenta debe invalidar sus sesiones activas de inmediato.

## 4. Componentes

### Core y API
- Backend inicial elegido: Python + FastAPI, con SQLAlchemy asíncrono.
- Mantener conversaciones y sesiones.
- Clasificar la intención y elegir modelo/agente/herramienta.
- Ejecutar llamadas con timeout, reintentos limitados y trazabilidad.
- Responder con estado de tarea y resultados parciales cuando proceda.

### AI Hub y Model Manager
- Descubrir modelos en catálogos públicos y en el registro local de Ollama.
- Mostrar nombre, familia, cuantización, tamaño, licencia, contexto publicado, modalidades y fuente.
- Estimar RAM/CPU/disco según cuantización, contexto y concurrencia; mostrar incertidumbre.
- Estados: compatible, recomendado ahora, viable con límites, no recomendado y no compatible.
- Instalar, actualizar y eliminar solo tras validación y confirmación; conservar Qwen 2.5 3B como modelo de reserva.
- Nunca descargar todos los modelos automáticamente.

### Agent Hub
- Catálogo de agentes desde GitHub y fuentes oficiales.
- Hermes Agent como integración candidata, no como modelo ni sustituto del Core.
- Revisar licencia, actividad, releases, dependencias, requisitos, permisos, telemetría y uso de APIs.
- Instalación aislada, versión fijada, rollback y desinstalación.

### Usuarios, privacidad y permisos
- Roles iniciales: `admin` y `user`; diseño extensible a operadores u otros roles más adelante.
- El administrador crea las cuentas, no hay registro público. Puede bloquear/desbloquear cuentas y revocar todas sus sesiones desde el panel.
- Bloquear una cuenta impide nuevos logins y también invalida sesiones ya abiertas; no elimina automáticamente sus datos.
- Conversaciones, memorias, proyectos, archivos, credenciales y trabajos privados pertenecen a un usuario. Los datos globales solo se comparten tras aprobación explícita.
- El administrador conserva la gestión global de VPS, proveedores, modelos y agentes. El usuario normal no puede instalar/eliminar modelos ni cambiar configuración global.
- Permisos de modelos por usuario: `local_models`, `paid_api_models`, `quota_limited_models` y permisos opcionales por proveedor. Los permisos de pago y cuotas externas están desactivados por defecto.
- El AI Router verifica permisos y presupuesto antes de llamar a un proveedor; la interfaz solo refleja esos permisos, no los sustituye.
- Mostrar proveedor, si es local o externo, coste o unidad de facturación, cuotas conocidas y límites antes del uso. Si el proveedor no expone consumo fiable, indicarlo como no medible en vez de inventar saldo.
- Límites por cuenta: concurrencia, frecuencia, presupuesto y cuota según las métricas que realmente soporte cada proveedor.
- Claves de API y conexiones externas se guardan por usuario o como credencial global administrada con permiso explícito; nunca se envían al navegador.

### Memoria y conocimiento
- Primera implementación en `backend/app/db.py` y `backend/app/main.py`: tabla `memories` y API CRUD/búsqueda.
- Ámbitos disponibles: `global`, `project` y `session`; estados: `candidate`, `verified`, `contested` y `archived`.
- Cada registro conserva categoría, importancia, confianza, tipo/referencia de fuente y marcas temporales.
- La búsqueda inicial es textual; no se presenta como búsqueda vectorial hasta integrar embeddings.
- La migración inicial de esquema está versionada en `backend/migrations/versions/0001_initial.py` y se gestiona con Alembic.
- Memoria episódica: mensajes y eventos de sesión.
- Memoria semántica: hechos y preferencias persistentes con procedencia.
- Memoria de proyecto: decisiones, tareas, archivos y estado.
- Base documental: fragmentos indexados y citas a su origen.
- Operaciones explícitas para consultar, corregir, exportar y eliminar.
- Detección de contradicciones y caducidad; no convertir una respuesta aislada en hecho confirmado.

### Learning Pipeline
- Primera fase implementada en la API: expedientes de aprendizaje, recogida secuencial de hasta tres modelos locales Ollama instalados, observaciones con procedencia, revisión manual y creación de recuerdos candidatos.
- Cada respuesta se almacena como observación pendiente; no se promociona automáticamente a conocimiento verificado.
- La ejecución usa `keep_alive: 0` para liberar el modelo tras cada turno y reducir la presión de memoria del VPS.
- Las puntuaciones manuales de relevancia, factualidad y utilidad sirven como rúbrica de revisión, no como garantía de verdad.
1. Capturar una salida o resultado con su fuente y versión del modelo.
2. Clasificar tema, sensibilidad, tipo de tarea y nivel de confianza.
3. Comparar con fuentes independientes o pruebas reproducibles.
4. Deduplicar y detectar contradicciones.
5. Guardar como candidato, no como verdad automática.
6. Promover a conocimiento validado tras evaluación.
7. Crear datasets de entrenamiento con consentimiento y filtros de datos personales/secretos.
8. Evaluar fine-tunes/LoRA frente a un conjunto de pruebas antes de habilitarlos.

Aprender de modelos con menos restricciones significa poder estudiar y comparar sus respuestas, incluidos contenidos de doble uso, sin asumir que son correctas ni ejecutar automáticamente sus instrucciones. Las pruebas ofensivas se limitan a sistemas propios o autorizados y a laboratorios aislados.

### Automation Bridge
- n8n sigue siendo el motor de automatización.
- El Core solicita ejecuciones mediante endpoints autenticados.
- Separar flujos de chat, memoria, ingestión, evaluación, mantenimiento y notificaciones.
- Webhooks con validación, secretos fuera del frontend y registros de ejecución.

### Hardware Advisor
- Detectar CPU, RAM total/disponible, GPU/VRAM, disco libre y carga de servicios.
- Estimar recursos de modelo + contexto + concurrencia y reservar margen para Coolify, n8n, Ollama y el sistema.
- Recalcular recomendaciones tras cambios de hardware.
- Simular escenarios futuros sin descargar ni instalar nada.

### Isolated Lab
- Contenedores efímeros y no privilegiados.
- Sin montaje del socket Docker ni acceso al host.
- Sin secretos del entorno principal.
- Red deshabilitada por defecto o restringida a objetivos de laboratorio explícitamente autorizados.
- Límites de CPU, RAM, disco, tiempo y procesos; destruir el entorno al terminar y conservar solo artefactos autorizados.
- Aprobación para acciones que cambien infraestructura o salgan del ámbito del laboratorio.

## 5. Persistencia propuesta

- PostgreSQL: usuarios, sesiones, conversaciones, tareas, auditoría y metadatos.
- pgvector: embeddings y recuperación semántica, sujeto a prueba de carga.
- Almacenamiento local compatible con S3 o volumen dedicado: archivos y artefactos.
- Redis opcional: colas/cache cuando haya necesidad real.
- Backups cifrados, política de retención y pruebas de restauración.

No introducir todos los servicios desde el primer despliegue. Empezar con PostgreSQL y almacenamiento local; añadir componentes cuando las pruebas lo justifiquen.

## 6. Módulos funcionales previstos

- Chat y Core.
- Memoria global, por sesión y por proyecto.
- Centro de aprendizaje.
- AI Hub / Model Manager / Hardware Advisor.
- Agent Hub / Hermes / catálogo GitHub.
- Code Studio y gestión GitHub/Coolify.
- Automation Center / n8n.
- File Manager y Knowledge Base.
- Web Research.
- Image, Video y Music Studio mediante motores especializados, indicando requisitos de GPU y servicios externos.
- Game Studio.
- Project Manager.
- Security Center, auditoría y monitorización.

## 7. Plan de implementación

### Etapa 0 — Auditoría y respaldo
- Documentar workflows v2 y v3, tablas, credenciales referenciadas y contratos JSON.
- Exportar workflows y respaldar configuración antes de cambios.
- Verificar la web actual: el archivo app.js apunta al webhook v3, pero README e index.html aún contienen textos que describen el chat como maqueta o pendiente. Corregir esa discrepancia después de validar extremo a extremo.

### Etapa 1 — Base fiable
- Crear API/backend separado en Docker.
- Añadir autenticación, health checks, configuración por variables de entorno y logs.
- Conectar Ollama mediante red interna.
- Conectar PostgreSQL y migraciones.
- Mantener el webhook v3 y la web actual operativos durante la transición.

### Etapa 2 — Memoria y Core
- Completar pruebas automatizadas de memoria, autorización y migraciones.
- Conectar memoria global, por sesión y por proyecto al Core sin exponer el token de servicio al navegador.
- Añadir resumen y recuperación semántica local con embeddings después de evaluar un modelo.
- Crear router inicial con Qwen 2.5 3B como fallback.

### Etapa 3 — AI Hub y agentes
- Catálogo de modelos, estimador de recursos y operaciones de instalación con confirmación.
- Catálogo de agentes con revisión y aislamiento.
- Integrar Hermes solo después de comprobar versión, licencia, dependencias y modo local.

### Etapa 4 — Aprendizaje
- Completar pruebas automatizadas del Learning Pipeline y añadir evaluación de contradicciones, verificación documental y datasets versionados.
- Benchmark de regresión para impedir que un fine-tune empeore tareas importantes.
- Fine-tuning/LoRA únicamente cuando haya datos suficientes y hardware apropiado.

### Etapa 5 — Herramientas y estudios
- Automatizaciones, archivos, código, investigación web, proyectos y laboratorios.
- Multimedia y videojuegos como módulos especializados y opcionales.

### Etapa 6 — Pruebas y migración
- Pruebas de carga, seguridad, backups/restauración, fallos de modelos y pérdida de conectividad.
- Despliegue paralelo en subdominio de staging.
- Migración gradual y rollback probado.
- Solo entonces cambiar el frontend de producción.

## 8. Criterios de aceptación

- La web no expone endpoints internos ni credenciales.
- El chat funciona con modelo local aunque no haya proveedores externos.
- Memoria consultable con procedencia y corrección/borrado.
- Recomendaciones de modelos basadas en recursos actuales y margen reservado.
- Ningún agente/repositorio se instala o ejecuta sin revisión y aislamiento.
- n8n puede reiniciarse sin perder datos persistentes.
- Backup y restauración probados.
- El sistema actual puede recuperarse mediante rollback.

## 9. Estado actual conocido

Infraestructura reportada: Ubuntu Server 24.04, Coolify, n8n, Ollama, Open WebUI, Qwen 2.5 3B, 8 vCPU, aproximadamente 23 GiB RAM, sin GPU NVIDIA. Dominios: `ia.clourithai.es`, `n8n.clourithai.es`, `app.clourithai.es`.

La web existente usa Nginx estático y `app.js` envía `{sessionId, message}` al webhook `/webhook/clourithai-chat-v3`. El estado del workflow debe verificarse mediante exportación y prueba; no se presupone que el contenido interno del workflow esté auditado.

## 10. Decisiones aún abiertas para la fase de implementación

- Política de autenticación y usuarios (solo uso personal inicialmente o multiusuario).
- Retención y cifrado de memoria/documentos.
- Elección final de base vectorial tras benchmark.
- Estrategia de autenticación de usuarios y BFF antes de exponer la API al frontend.
- Proveedores externos opcionales que se habilitarán explícitamente.
- Capacidad de ejecución de laboratorio según límites reales del VPS.


### Gestión exclusiva del catálogo y claves personales

- Solo el administrador puede buscar, descargar, instalar, actualizar, eliminar o habilitar modelos globalmente. Estas operaciones se protegen en el backend, no solo en la interfaz.
- Los usuarios normales solo pueden usar modelos ya instalados y autorizados explícitamente para su cuenta. El AI Router vuelve a comprobar el permiso justo antes de llamar al modelo.
- Los permisos pueden aplicarse a capacidades, proveedores y modelos concretos. Los permisos de pago y cuotas externas se deniegan por defecto; una denegación específica prevalece sobre un permiso general.
- Cada usuario puede guardar sus propias API Keys para proveedores autorizados. Se cifran en servidor con cifrado autenticado y clave maestra externa a la base de datos; no se devuelven en claro, no se registran en logs y no se comparten.
- Una clave personal no permite saltarse las autorizaciones del administrador: se exige clave válida, permiso del proveedor/modelo y cuota/presupuesto aplicable.
- El administrador puede revocar el permiso de un proveedor o modelo para una cuenta sin afectar a las demás. El detalle técnico y los tests obligatorios están en `docs/MULTIUSER-MODEL-CONTROL-AND-API-KEYS.md`.



## 11. Integration Hub — servicios externos, APIs, web y MCP

ClourithAI tendrá un Integration Hub para conectar servicios externos y sitios web sin acoplar cada integración al Core. El diseño es local-first: las conexiones externas son opcionales, se habilitan de forma explícita y nunca se requieren para el chat local con Ollama.

### Tipos de conexión
- Conectores nativos/API: adaptadores versionados para GitHub, GitLab, n8n, Coolify, Docker y otros servicios con API estable.
- MCP: clientes MCP para descubrir herramientas y recursos de servidores aprobados, con permisos y esquemas revisados antes de habilitarlos.
- Webhooks/eventos: recibir eventos autenticados y emitir callbacks firmados, con protección contra repetición.
- Navegación web: investigación y lectura de páginas públicas; automatización de navegador solo mediante un worker aislado y con dominios/permisos permitidos.
- Conectores comunitarios: catálogo de extensiones de terceros con repositorio, autor, licencia, versión fijada, actividad, dependencias, permisos solicitados y estado de revisión. Descubrir no equivale a instalar ni ejecutar.

### Control por usuario y por acción
Cada conexión tendrá propietario o ámbito (personal, shared, admin) y una política por usuario. Los permisos se separan por operación: read, write, admin, execute y delete; no se concede escritura por el mero hecho de permitir lectura. El administrador puede habilitar, limitar o revocar una conexión para usuarios concretos, y los usuarios pueden administrar sus conexiones personales dentro de los proveedores autorizados.

### Credenciales y privacidad
- OAuth con scopes mínimos cuando el proveedor lo soporte; en otro caso, API token personal o de servicio.
- Secretos cifrados en servidor con AES-GCM y clave maestra externa a la base de datos; nunca en frontend, prompts, logs o respuestas.
- Cada usuario usa sus propias credenciales por defecto. Las credenciales compartidas son una excepción explícita del administrador, con alcance y auditoría.
- El backend resuelve la credencial del usuario propietario justo antes de ejecutar la herramienta y comprueba el permiso en cada invocación.
- Revocar una conexión invalida sus credenciales/tokens y bloquea nuevas ejecuciones.

### Ejemplo GitHub
El conector GitHub podrá leer repositorios, ramas, commits, issues y pull requests; proponer cambios, crear ramas y PRs; y ejecutar operaciones de escritura solo si el usuario y el administrador tienen concedidos esos scopes. Borrar repositorios, cambiar configuración sensible, administrar organizaciones o fusionar PRs requerirá una confirmación reforzada y permiso explícito. Nunca se usará una cuenta personal del administrador para ocultar qué usuario inició la acción.

### Seguridad de herramientas
- Allowlist de conectores, herramientas, hosts y dominios; validación estricta de URLs para evitar SSRF y acceso a redes internas/metadata.
- Workers separados, sin acceso al socket Docker, secretos globales ni filesystem del host.
- Timeouts, límites de tamaño, rate limits, presupuestos y cancelación.
- Aprobación previa para escrituras externas, despliegues, pagos, borrados o acciones irreversibles.
- Registro de usuario, conexión, herramienta, operación, recurso objetivo, resultado y hora; nunca registrar secretos.
- Los resultados externos se consideran datos no confiables: no pueden alterar políticas ni instrucciones del sistema.

### API interna propuesta
- GET /api/v1/integrations/catalog — conectores disponibles y estado de revisión.
- GET /api/v1/integrations/connections — conexiones visibles para el usuario actual.
- POST /api/v1/integrations/connections — crear conexión personal o compartida autorizada.
- PATCH /api/v1/integrations/connections/{id}/permissions — administración de permisos por usuario/operación.
- POST /api/v1/integrations/connections/{id}/revoke — revocar conexión.
- POST /api/v1/integrations/tools/{tool_id}/invoke — invocación autenticada con comprobación de permisos y auditoría.

### Orden de implementación
1. GitHub como primer conector, inicialmente lectura de repositorios y metadatos.
2. GitHub escritura controlada: ramas, commits y pull requests, con confirmaciones.
3. n8n y Coolify mediante adaptadores internos limitados.
4. MCP con registro de servidores aprobados y revisión de herramientas.
5. Navegador aislado para páginas externas y automatización web.
6. Catálogo de conectores de terceros y sistema de instalación/actualización/rollback.

Este módulo está especificado como parte del objetivo v4; no debe considerarse disponible en producción hasta implementar adaptadores, migraciones, UI y pruebas de autorización multiusuario.


## 12. Desktop Control — companion local para Windows y otros equipos

ClourithAI podrá controlar el ordenador del usuario cuando este lo solicite, mediante una aplicación companion instalada y emparejada en el propio equipo. El VPS no obtiene acceso al PC por el mero hecho de estar conectado a Internet: el companion inicia una conexión saliente autenticada con ClourithAI y solo expone las capacidades autorizadas.

### Capacidades previstas
- Capturar pantalla bajo demanda y describirla mediante visión/OCR.
- Controlar ratón y teclado, abrir ventanas y cambiar entre aplicaciones.
- Automatizar navegador y páginas web; preferir Playwright o APIs oficiales cuando sean más fiables que los clics.
- Gestionar archivos dentro de carpetas autorizadas.
- Ejecutar comandos y scripts locales solo en un entorno de trabajo delimitado y con política explícita.
- Abrir aplicaciones, editar proyectos y ayudar con herramientas de desarrollo.
- Informar de cada paso y devolver capturas/resultados al chat.

### Modos de operación
- Observación: solo lectura de pantalla y estado permitido.
- Asistencia: propone acciones y pide aprobación antes de ejecutarlas.
- Control supervisado: puede realizar una secuencia de acciones dentro de los permisos concedidos, mostrando progreso y permitiendo detenerla.
- Automatización programada: desactivada por defecto; requiere autorización específica, alcance limitado y registro de actividad.

### Seguridad obligatoria
- Emparejamiento explícito del dispositivo, identidad por usuario y revocación inmediata desde ClourithAI.
- Conexión saliente cifrada; no abrir puertos de escritorio remoto en el router/VPS como requisito.
- Permisos separados para pantalla, teclado/ratón, navegador, archivos y terminal.
- Carpetas permitidas por defecto; no acceder a contraseñas, gestores de credenciales, sesiones bancarias ni archivos privados fuera del alcance autorizado.
- Confirmación reforzada antes de instalar software, ejecutar comandos privilegiados, borrar o sobrescribir archivos, enviar mensajes, publicar contenido, realizar compras, cambiar seguridad o administrar cuentas.
- Secretos nunca se envían al modelo ni se guardan en capturas/logs. Enmascarar ventanas sensibles cuando sea posible.
- Indicador visible de control activo, botón de parada inmediata, expiración de sesión y registro auditable de acciones.
- Actualizaciones firmadas, mínimo privilegio y aislamiento del worker. No exponer un shell remoto general al agente.

### Arquitectura
El companion local mantendrá una conexión autenticada con el backend y recibirá únicamente tareas autorizadas. El backend valida usuario, dispositivo, permiso por capacidad y aprobación requerida antes de enviar cada acción. Las acciones y resultados se vinculan a una sesión y a un registro de auditoría. El companion debe seguir siendo seguro si pierde conexión: detener la secuencia, no ejecutar tareas pendientes en segundo plano y cerrar la sesión de control.

### Implementación por fases
1. Companion Windows: emparejamiento, estado online/offline, captura de pantalla solicitada y parada inmediata.
2. Control supervisado de teclado/ratón y navegador con confirmaciones.
3. Automatización de archivos y aplicaciones con carpetas allowlist.
4. Terminal aislada y tareas de desarrollo con permisos temporales.
5. Soporte para macOS/Linux y automatizaciones programadas después de pruebas de seguridad.

El control del PC es una capacidad planificada; no está activo ni instalado en los equipos del usuario. Debe probarse primero en un equipo de laboratorio y no desplegarse como acceso remoto abierto.


## 13. Project & Task Service

La especificación detallada de propiedad, privacidad, entidades, API, integración con n8n, confirmaciones y pruebas de aceptación está en [docs/PROJECT-TASK-AUTOMATION-SPEC.md](PROJECT-TASK-AUTOMATION-SPEC.md). Cada proyecto y sus tareas pertenecen a una cuenta; la compartición queda desactivada hasta implementar permisos explícitos. Las ejecuciones externas usan la identidad y credenciales del usuario propietario, nunca las de otro usuario. Esta especificación no implica que el módulo esté implementado o desplegado.


La especificación del protocolo local, emparejamiento, permisos por capacidad, confirmaciones, parada de emergencia, privacidad y actualizaciones del companion está en [docs/DESKTOP-COMPANION-SECURITY-SPEC.md](DESKTOP-COMPANION-SECURITY-SPEC.md). La aplicación no debe instalarse ni habilitarse hasta completar sus pruebas de aceptación.


## Estado real de implementación

La matriz viva de módulos, lo implementado frente a lo pendiente, las pruebas CI y los bloqueos antes de staging se mantiene en [V4-IMPLEMENTATION-STATUS.md](./V4-IMPLEMENTATION-STATUS.md). No interpretar esta arquitectura como una declaración de que todos los módulos ya están construidos.


### GitHub: escritura controlada de pull requests

- GitHub ya permite lectura de identidad y repositorios con credenciales personales cifradas.
- Se añadió creación de pull requests con repositorio, rama origen, rama destino, título y descripción.
- La operación exige confirmación explícita desde la interfaz, valida el identificador de repositorio y no acepta URLs/hosts arbitrarios.
- La API usa el token personal del usuario y requiere que GitHub conceda el permiso de escritura correspondiente. No se crean ramas ni commits automáticamente.
- Las creaciones se registran en la auditoría sin almacenar tokens.


## Code Studio project workspace

Each project may contain private UTF-8 text/code files stored with owner and project ownership in the Core database. The workspace API validates relative paths, blocks traversal, `.git`, `.env` variants (except `.env.example`) and private-key files, and applies 512 KiB per-file, 10 MiB per-project and 500-file limits. Writes use SHA-256 optimistic concurrency. ZIP import validates path names, symlinks/special files, encrypted entries, compression ratios, file count, expanded size, UTF-8 and binary NULs before writing any file; conflicting paths abort the entire import. ZIP export preserves only stored workspace files. Static HTML preview uses an empty iframe sandbox and a restrictive CSP; scripts, forms, external connections and navigation are disabled. No project code is executed by Core.

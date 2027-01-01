# ClourithAI v4 — Arquitectura objetivo

Estado: diseño inicial, no desplegado. Esta rama no modifica `main` ni los servicios activos del VPS.

## 1. Objetivo

Convertir ClourithAI en una plataforma modular de IA autoalojada, ampliable por componentes, con prioridad a modelos locales y sin APIs de pago por defecto. La interfaz actual seguirá siendo la puerta de entrada; el sistema nuevo se desarrollará y probará aparte antes de sustituir nada.

## 2. Principios de producto

- Local-first: Ollama y servicios propios como primera opción.
- Coste controlado: proveedores externos opcionales, desactivados por defecto.
- Modularidad: un backend coordinador y servicios/subflujos especializados; evitar un workflow n8n monolítico.
- Memoria propia: separar memoria de conversación, memoria de usuario/proyecto y base documental.
- Aprendizaje verificable: recopilar, comparar y evaluar salidas de modelos; conservar procedencia, versión, fecha y evaluación.
- Ampliación progresiva: inventario de hardware y capacidades detectadas en tiempo de ejecución.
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

La web no debe llamar directamente a Ollama, n8n ni a servicios internos. Toda llamada pasa por la API autenticada para centralizar permisos, límites, sesiones y registros.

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

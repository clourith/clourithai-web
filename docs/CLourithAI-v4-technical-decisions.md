# ClourithAI v4 — decisiones técnicas y contratos

Este documento complementa `CLourithAI-v4-architecture.md`. Las versiones concretas de imágenes y dependencias se fijarán al preparar el despliegue, después de comprobar compatibilidad y vulnerabilidades. No usar etiquetas flotantes en producción.

## ADR-001 — Backend

**Decisión provisional: Python + FastAPI.**

Motivos:
- Integración sencilla con ecosistema de IA, embeddings, evaluación y procesamiento documental.
- API HTTP tipada y validable.
- Separación limpia entre API, workers y conectores.
- Mantener la interfaz web estática servida por Nginx.

El backend será un servicio nuevo, no una sustitución inmediata de n8n. Las operaciones lentas se enviarán a tareas asíncronas; las peticiones de chat tendrán límites de tiempo y streaming.

## ADR-002 — Persistencia

**PostgreSQL como almacén principal y pgvector como extensión inicial de búsqueda vectorial.**

Tablas iniciales previstas:
- `users`, `sessions`, `conversations`, `messages`
- `memories`, `memory_sources`, `memory_versions)
- `projects`, `project_members`, `project_events)
- `knowledge_documents`, `knowledge_chunks), `embeddings`
- `models`, `model_capabilities`, `model_benchmarks)
- `agents`, `agent_versions`, `agent_reviews`
- `tasks`, `task_runs`, `tool_invocations`
- `learning_candidates`, `evaluations`, `dataset_versions`
- `audit_events`, `system_snapshots`

Los nombres son esquema lógico inicial; se normalizarán antes de crear migraciones. Los binarios no se guardarán como blobs grandes en tablas: se almacenarán en un volumen dedicado y la base guardará metadatos, hash, propietario y permisos.

pgvector permite mantener vectores junto al resto de los datos en PostgreSQL, con búsqueda exacta o aproximada. Se medirá su rendimiento antes de considerar una base vectorial separada. Referencia: https://github.com/pgvector/pgvector

## ADR-003 — Ollama

Ollama será el proveedor local principal. El backend consultará sus endpoints internos para:
- listar modelos instalados;
- obtener información de cada modelo;
- listar modelos en ejecución;
- generar chat y embeddings cuando el modelo/endpoint lo permita;
- iniciar descargas y seguir su estado;
- borrar modelos solo tras comprobar dependencias y recibir confirmación.

La API oficial incluye endpoints para listar, inspeccionar, descargar, eliminar modelos y generar chat; el chat puede devolver streaming. Referencia: https://github.com/ollama/ollama/blob/main/docs/api.md

No exponer el puerto de Ollama a Internet. Solo accesible desde la red privada de contenedores.

## ADR-004 — n8n

n8n continuará como motor de automatización, no como base de datos de memoria ni como cerebro central. El backend llamará a workflows concretos mediante un puente autenticado. Cada workflow tendrá contrato de entrada/salida, versión y propósito.

Los webhooks deben exigir autenticación adecuada; n8n documenta Basic, Header, JWT y OAuth2, además de listas de IP permitidas. Las URL de producción se registran al publicar y sus ejecuciones se consultan desde la pestaña de ejecuciones. Referencias:
- https://docs.n8n.io/integrations/builtin/core-nodes/n8n-nodes-base.webhook/
- https://docs.n8n.io/integrations/builtin/credentials/webhook/

No habilitar queue mode ni Redis en la primera fase: el VPS actual no necesita complejidad adicional hasta que métricas reales lo justifiquen.

## ADR-005 — Hermes Agent

Hermes se tratará como agente externo opcional y aislado. No se fusionará su almacenamiento privado con la memoria principal. ClourithAI podrá solicitarle tareas mediante un adaptador y guardar en su memoria solo resultados seleccionados con procedencia.

La documentación oficial indica licencia MIT y soporte para endpoints propios/locales, incluido Ollama; el agente también admite proveedores de pago, que no se activarán por defecto. Antes de instalar se fijarán versión/commit, se revisarán permisos y dependencias y se ejecutará en contenedor sin privilegios. Referencias:
- https://github.com/NousResearch/hermes-agent
- https://github.com/NousResearch/hermes-agent/blob/main/website/docs/integrations/providers.md

## Contratos de API iniciales

Prefijo: `/api/v1`. JSON UTF-8. Todas las rutas privadas requieren autenticación. Cada petición debe incluir `request_id`; operaciones largas devuelven `task_id`.

### Chat

`POST /api/v1/chat`

Entrada:
```json
{
  "session_id": "uuid",
  "project_id": null,
  "message": "Hola",
  "attachments": [],
  "preferences": {
    "provider_mode": "local_first",
    "stream": true
  }
}
```

Salida no streaming:
```json
{
  "request_id": "uuid",
  "session_id": "uuid",
  "reply": "Respuesta del asistente",
  "model": {
    "provider": "ollama",
    "name": "qwen2.5:3b"
  },
  "sources": [],
  "task_id": null
}
```

La compatibilidad con el frontend actual se mantendrá temporalmente mediante un adaptador para `{sessionId, message}` y respuesta `{reply}`. No cambiar el webhook v3 hasta que el endpoint nuevo supere las pruebas.

### Modelos

- `GET /api/v1/models`: catálogo local y estado.
- `GET /api/v1/models/recommendations`: recomendación basada en hardware detectado.
- `POST /api/v1/models/pull`: solicita descarga; devuelve `task_id`.
- `DELETE /api/v1/models/{model_id}`: exige confirmación explícita y comprueba si el modelo es fallback o está en uso.
- `GET /api/v1/tasks/{task_id}`: progreso y resultado.

La recomendación incluirá RAM libre observada, margen reservado, memoria estimada del modelo/contexto, CPU/GPU, disco disponible, concurrencia prevista, fecha de medición y nivel de confianza. Si faltan datos, mostrará "estimación incompleta".

### Memoria

- `GET /api/v1/memories/search?q=...`
- `POST /api/v1/memories`
- `PATCH /api/v1/memories/{id}`
- `DELETE /api/v1/memories/{id}`

Cada memoria tendrá tipo, contenido, propietario/ámbito, fuente, fecha de creación, última verificación, confianza, estado (candidate/verified/contested/archived) y versión. No guardar secretos, claves ni contraseñas como memoria.

### Agentes

- `GET /api/v1/agents`
- `GET /api/v1/agents/{id}`
- `POST /api/v1/agents/{id}/runs`

El catálogo separará descubrimiento de instalación. Descubrir un repo nunca ejecuta su código. Instalación requiere revisión y aprobación; ejecución se hace en sandbox.

## Seguridad mínima de la primera versión

- Secretos en variables/secretos de Coolify, nunca en Git ni en JavaScript del navegador.
- Autenticación en API y protección CSRF si se usan cookies.
- CORS limitado a `https://app.clourithai.es`.
- Rate limiting, límites de tamaño, timeout y validación de esquemas.
- Logs sin prompts sensibles, tokens ni credenciales.
- Auditoría para cambios de configuración, instalaciones, borrados y ejecuciones de herramientas.
- Herramientas con lista permitida y permisos por operación.
- Contenedores sin modo privilegiado, sin Docker socket y sin montar el sistema de archivos del host.
- Copias de seguridad cifradas y restauración probada.

## Plan de pruebas técnicas

1. Salud y conectividad API ↔ Ollama ↔ PostgreSQL.
2. Chat con Qwen local, streaming y timeout.
3. Reanudación de sesión y creación de chat nuevo.
4. Memoria con fuente, edición, corrección y borrado.
5. Fallo de Ollama: respuesta controlada y fallback sin llamadas de pago.
6. Recomendador de modelos con RAM/disco reales y margen reservado.
7. Descarga cancelada, error de red y recuperación.
8. Webhook n8n sin autenticación debe fallar; con credencial válida debe responder.
9. Agente en sandbox sin acceso a secretos ni host.
10. Backup y restauración completa en entorno de prueba.

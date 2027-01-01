# ClourithAI Core API — scaffold

Estado: prototipo interno en la rama `v4-architecture`. No está desplegado ni conectado a la web de producción.

## Funciones
- `GET /healthz`: comprobación básica.
- `GET /readyz`: comprueba Ollama y la base de datos.
- `GET /api/v1/models`: inventario de modelos instalados en Ollama.
- `POST /api/v1/chat`: conversación con Ollama y persistencia de turnos.
- Mantiene contexto de los últimos `CONVERSATION_CONTEXT_MESSAGES` mensajes por sesión.
- Solo permite seleccionar modelos que aparezcan en el inventario local de Ollama; no descarga modelos a partir de peticiones de chat.
- Acepta `sessionId` para compatibilidad con el frontend y `session_id` internamente.
- Token Bearer obligatorio en producción.
- CORS configurable y limitado por defecto a `https://app.clourithai.es`.

## Variables
- `ENVIRONMENT=development` (usar `production` al desplegar).
- `API_TOKEN`: secreto largo aleatorio; obligatorio en producción.
- `OLLAMA_BASE_URL=http://ollama-api:11434`.
- `OLLAMA_MODEL=qwen2.5:3b`.
- `ALLOWED_ORIGINS=https://app.clourithai.es`.
- `REQUEST_TIMEOUT_SECONDS=120`.
- `DATABASE_URL=sqlite+aiosqlite:///./clourithai.db` para pruebas. En staging/producción usar PostgreSQL, por ejemplo `postgresql+asyncpg://usuario:clave@postgres:5432/clourithai`.
- `CONVERSATION_CONTEXT_MESSAGES=20`.

## Importante
El bootstrap usa `metadata.create_all` solo para acelerar el prototipo. Antes de staging/producción debe sustituirse por migraciones Alembic versionadas. El contenedor debe montar un volumen persistente si se usa SQLite. PostgreSQL será la base de datos prevista para el despliegue.

El endpoint todavía no implementa autenticación de usuarios, autorización por propietario de sesión, streaming, borrado/exportación ni protección CSRF. El token de servicio no debe incluirse en el navegador. No exponer esta API públicamente hasta implementar un BFF/login seguro.

No cambiar el webhook v3 de producción durante esta fase.

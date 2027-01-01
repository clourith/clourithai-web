# ClourithAI Core API — scaffold

Estado: prototipo de backend para pruebas en la rama `v4-architecture`. No está desplegado ni conectado a la web de producción.

## Funciones actuales
- `GET /healthz`: comprobación básica de proceso.
- `GET /readyz`: comprueba que Ollama responde.
- `POST /api/v1/chat`: envía un mensaje a un modelo local de Ollama.
- Acepta `sessionId` para compatibilidad con el frontend actual y `session_id` como forma interna.
- Token Bearer opcional en desarrollo y obligatorio en `ENVIRONMENT=production`.
- CORS limitado por `ALLOWED_ORIGINS`.

## Variables
- `ENVIRONMENT=development` (usar `production` al desplegar).
- `API_TOKEN`: secreto largo aleatorio; obligatorio en producción.
- `OLLAMA_BASE_URL=http://ollama-api:11434`: ajustar al nombre de servicio alcanzable desde la red Docker de Coolify.
- `OLLAMA_MODEL=qwen2.5:3b`.
- `ALLOWED_ORIGINS=https://app.clourithai.es`.
- `REQUEST_TIMEOUT_SECONDS=120`.

## Ejecución local
Desde esta carpeta:
```bash
docker build -t clourithai-core:dev .
docker run --rm -p 8000:8000 \
  -e OLLAMA_BASE_URL=http://host.docker.internal:11434 \
  -e ENVIRONMENT=development \
  clourithai-core:dev
```

En Linux puede ser necesario añadir `--add-host=host.docker.internal:host-gateway`. En Coolify, usar el hostname interno real de Ollama y compartir una red Docker. No publicar el puerto 11434 en Internet.

## Límites deliberados
Este scaffold todavía no implementa persistencia, autenticación de usuarios, streaming, memoria ni enrutamiento multi-modelo. No debe exponerse públicamente ni sustituir el webhook v3 hasta añadir esas capas y completar pruebas.

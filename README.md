# ClourithAI v4 — desarrollo aislado

Este repositorio contiene la interfaz web y el backend Core de ClourithAI. La rama `main` corresponde a la línea de producción existente; el desarrollo v4 se realiza en `v4-architecture`.

## Componentes

- **Frontend:** SPA servida por Nginx, con login y sesión, chat, módulos de administración, proyectos, automatizaciones, archivos, base de conocimiento, integraciones y colaboración de modelos.
- **Core API:** FastAPI en `backend/`, con SQLAlchemy y migraciones Alembic.
- **Workers:** worker independiente para automatizaciones y worker local de transcripción de voz.
- **Modelos:** integración con Ollama local. Las operaciones de gestión del catálogo están reservadas al administrador.
- **Búsqueda:** integración opcional con SearXNG privado.

## Desarrollo local

Requisitos: Docker y Docker Compose (o Python 3.12 para ejecutar el backend directamente).

Para revisar el backend:

```bash
cd backend
pip install -r requirements-dev.txt
PYTHONPATH=. pytest -q
```

Las migraciones se gestionan con Alembic. En CI se comprueba `alembic upgrade head` sobre SQLite; staging debe validarse con la base de datos real elegida antes de desplegar.

## Arquitectura y seguridad

- La SPA usa rutas relativas `/api/v1`; Nginx reenvía `/api/` al Core privado mediante `CORE_API_URL`.
- El Core no debe exponerse directamente a Internet. Frontend y Core deben compartir una red Docker privada y el proxy de confianza debe terminar TLS.
- No existe registro público abierto: el primer administrador se configura mediante secretos de entorno y las cuentas normales se crean desde la administración.
- Las sesiones usan cookies seguras y protección CSRF. Los datos privados se filtran por propietario en el backend.
- Los permisos de modelos, automatizaciones y proveedores se conceden desde administración; el acceso a APIs de pago permanece denegado por defecto.
- No guardar secretos, hashes de contraseñas, tokens ni claves API en Git.

Consulta:
- `docs/CLourithAI-v4-architecture.md`
- `docs/CLourithAI-v4-technical-decisions.md`
- `docs/V4-IMPLEMENTATION-STATUS.md`
- `docs/V4-STAGING-DEPLOYMENT-RUNBOOK.md`
- `docs/architecture/multi-tenant-security.md`

## Estado y despliegue

La rama `v4-architecture` es una rama de desarrollo y **no está desplegada en producción**. No cambiar el servicio de Coolify ni ejecutar migraciones sobre la base de datos de producción desde esta rama. Antes de desplegar se requieren pruebas completas en staging, revisión de seguridad, configuración de secretos, persistencia de volúmenes, backups y verificación de workers.

El estado de cada módulo y sus limitaciones se documenta en `docs/V4-IMPLEMENTATION-STATUS.md`. CI ejecuta pruebas del backend, validación de migraciones, sintaxis del frontend y builds de contenedores.

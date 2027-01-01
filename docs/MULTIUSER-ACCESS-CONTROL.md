# ClourithAI v4 — Multiusuario y control de acceso

Estado: especificación aprobada; implementación backend/UI pendiente en la rama `v4-architecture`.
Fecha: 2027-01-01.

## Objetivo

Una instancia de ClourithAI servirá a un administrador y a un número ampliable de familiares/amigos. Cada persona usará su propia cuenta. No se crean VPS ni copias de modelos por usuario.

## Cuentas y roles

- `admin`: controla usuarios, permisos, modelos, agentes, proveedores, límites globales, configuración y recursos del VPS.
- `user`: utiliza las funciones que el administrador le habilite; no administra la infraestructura ni cambia políticas globales.
- No hay registro público. Solo un administrador activo puede crear nuevas cuentas.
- El administrador puede bloquear y desbloquear cada cuenta individualmente.
- Bloquear: deshabilitar la cuenta, revocar todas sus sesiones, rechazar nuevas autenticaciones y solicitudes ya abiertas en la siguiente comprobación de autorización.
- Desbloquear: reactivar la cuenta sin restaurar sesiones antiguas; el usuario debe iniciar sesión otra vez.
- No se permite bloquear o eliminar al último administrador activo.
- El bloqueo no borra los datos. Borrado/exportación y retención son acciones distintas y explícitas.

## Privacidad y propiedad de datos

Cada conversación, memoria privada, proyecto, archivo, conexión/credencial y ejecución privada tiene un propietario `user_id`. Todas las rutas consultan y modifican datos aplicando el propietario autenticado en el servidor. Un UUID conocido no concede acceso.

La memoria global compartida se crea solo mediante publicación/aprobación explícita. El aprendizaje no incorpora automáticamente conversaciones privadas de otros usuarios. Los modelos y agentes instalados son infraestructura compartida, pero sus permisos de uso se controlan por cuenta.

## Matriz de permisos de modelos

| Categoría | Valor predeterminado para usuarios | Control del administrador |
|---|---|---|
| Modelos locales gratuitos | Denegado hasta conceder permiso | Permitir/denegar por cuenta |
| Modelos/API de pago | Denegado | Permitir/denegar por cuenta y proveedor |
| Modelos/proveedores con cuota o límite | Denegado | Permitir/denegar por cuenta y proveedor |
| Modelos compartidos instalados | Sin acceso implícito | Autorizar categorías/modelos concretos |

Los permisos se comprobarán en backend antes de cada llamada, no solo en la interfaz. La denegación de un permiso debe aplicarse a las nuevas llamadas incluso si el usuario conserva una sesión abierta.

## Costes, cuotas y límites

- Mostrar si la llamada es local o externa, proveedor, modelo, unidad de facturación, límites y coste estimado cuando el proveedor publique esos datos.
- Cuotas y presupuestos configurables por usuario y proveedor.
- Medir consumo real solo cuando el proveedor facilite datos verificables. Si no, mostrar claramente que el consumo no se puede medir con precisión.
- No permitir que una cuenta normal use una clave de API global solo porque exista en el servidor: requiere permiso explícito y presupuesto asignado.
- El administrador puede retirar el permiso o poner el presupuesto a cero en cualquier momento.
- El uso local también puede limitarse por concurrencia, frecuencia y prioridad para que una cuenta no monopolice el VPS.

## Pruebas obligatorias antes de staging

1. Usuario A no puede leer ni modificar chats, memorias, proyectos o archivos del usuario B.
2. Un usuario bloqueado no puede iniciar sesión y sus sesiones previas dejan de funcionar.
3. Desbloquear no reactiva sesiones revocadas.
4. Un usuario normal no puede crear/bloquear usuarios, instalar/eliminar modelos ni cambiar configuración global.
5. API/modelos de pago y proveedores con cuotas son rechazados por defecto.
6. Retirar el permiso impide nuevas llamadas aunque la sesión siga activa.
7. Límites y consumo no se presentan como exactos si el proveedor no da datos suficientes.
8. No se puede bloquear al último administrador activo.
9. Migraciones y restauración mantienen propietarios y permisos.
10. No hay registro público ni credenciales predeterminadas.

## Orden de implementación

1. Tabla de usuarios y roles; bootstrap del primer administrador mediante secreto fuera del repositorio.
2. Sesiones vinculadas a usuario y autenticación username/password.
3. API/panel de administración de usuarios y bloqueo inmediato.
4. Propiedad y aislamiento de todos los datos privados.
5. Permisos por cuenta para modelos locales, de pago y con cuotas.
6. Cuotas, presupuestos, auditoría y pruebas de seguridad.
7. Integración del login y panel con la SPA.
8. Pruebas completas en staging; producción permanece intacta hasta aprobación.

# ADR-001: Autenticación y frontera de seguridad de ClourithAI v4

Estado: aceptada para la implementación de v4; todavía no desplegada.
Fecha: 2027-01-01
Ámbito: rama `v4-architecture`.

## Contexto

El Core API actual protege las rutas con `API_TOKEN` en una cabecera Bearer. Es apropiado como secreto de servicio entre contenedores, pero no como credencial de una SPA: cualquier secreto incluido en JavaScript, HTML o almacenamiento del navegador puede ser extraído. El backend tiene un login de prueba de administrador, pero aún no implementa cuentas multiusuario ni autorización por propietario. El producto debe admitir al administrador, familiares y amigos con cuentas independientes.

La interfaz actual se sirve desde `app.clourithai.es`. El Core debe permanecer privado y no se debe cambiar el webhook v3 de producción durante esta fase.

## Decisión

Adoptar un patrón de mismo origen con proxy inverso:

1. El navegador se comunica únicamente con rutas relativas bajo `https://app.clourithai.es/api/`.
2. El servidor web de la aplicación (Nginx) reenvía esas rutas al servicio Core por la red privada de contenedores.
3. El Core no se publica directamente en Internet. El puerto 8000 solo es accesible desde la red privada.
4. `API_TOKEN` sigue existiendo únicamente para autenticación servicio-a-servicio, se guarda como secreto en Coolify y nunca se entrega al navegador.
5. La autenticación de cada persona se realiza con usuario y contraseña individuales, roles persistidos y sesiones opacas vinculadas a la cuenta. No habrá registro público: el administrador crea, desactiva y reactiva cuentas.
6. La sesión web se transporta en cookie `HttpOnly; Secure; SameSite=Strict`, con expiración limitada y rotación al iniciar sesión.
7. Las operaciones que cambian estado requieren protección CSRF mediante token aleatorio vinculado a la sesión y enviado en una cabecera personalizada. El token CSRF no es una credencial de autenticación.
8. No habrá contraseña predeterminada ni endpoint público de registro. La cuenta inicial de administrador se crea mediante bootstrap seguro con secretos suministrados fuera del repositorio; las cuentas posteriores solo las crea un administrador.
9. El backend aplicará límites de intentos de login compartidos entre réplicas mediante almacenamiento persistente, no un contador solo en memoria.
10. Las sesiones podrán revocarse al cerrar sesión, al cambiar la contraseña, al desactivar/bloquear una cuenta o al expirar. El bloqueo revoca todas las sesiones activas del usuario de inmediato. Se almacenará el hash del identificador de sesión, no el valor de la cookie.
11. Los datos personales (conversaciones, memorias, proyectos, archivos, credenciales y ejecuciones privadas) tendrán propietario y aislamiento obligatorio por `user_id`. Los datos globales solo se compartirán mediante una acción explícita de publicación/aprobación.
12. El administrador podrá gestionar permisos por cuenta y categoría de modelo: modelos locales, proveedores externos de pago/API y modelos/proveedores con cuotas o límites. El acceso a proveedores de pago y a cuotas externas estará denegado por defecto para usuarios normales. Se podrán definir proveedores permitidos, presupuestos y cuotas por usuario cuando el proveedor exponga métricas fiables.

## Controles obligatorios para considerar el login terminado

- Hash de contraseñas con Argon2id y parámetros seguros de la biblioteca mantenida.
- Comparaciones de secretos en tiempo constante cuando corresponda.
- Identificadores de sesión criptográficamente aleatorios; nunca UUID predecibles como credenciales.
- Cookies sin atributo Domain, con Path restringido cuando sea viable, HttpOnly, Secure y SameSite Strict.
- CSRF validado en todas las rutas mutables autenticadas; no confiar solo en CORS.
- Rate limit persistente por origen de red y cuenta, respuestas de error que no revelen si la cuenta existe y tiempos de espera progresivos.
- Límites de tamaño de petición, timeout, concurrencia y longitud de prompts.
- Cabeceras de proxy confiables configuradas solo para el proxy conocido; no confiar en X-Forwarded-For de clientes directos.
- No registrar contraseñas, cookies, tokens, prompts ni respuestas sensibles.
- Autorización por propietario en cada consulta y mutación de conversaciones, proyectos, archivos, memorias y aprendizaje. No confiar en IDs enviados por el cliente.
- Bloqueo de cuenta transaccional: marcar `is_active=false`, revocar todas las sesiones y denegar nuevos logins/solicitudes existentes.
- Roles mínimos `admin` y `user`; solo admin puede crear/desactivar usuarios, gestionar modelos globales, agentes, proveedores, secretos y recursos VPS.
- Permisos explícitos por usuario para modelos locales, modelos externos de pago y proveedores/modelos sujetos a cuotas. Denegación por defecto para APIs de pago. Comprobar permiso también en el backend justo antes de enrutar la petición; ocultar un botón en la UI no es autorización.
- Límites de presupuesto/cuota y auditoría de consumo solo cuando la integración del proveedor devuelva datos verificables. No prometer medición exacta si el proveedor no la ofrece.
- Aislamiento por usuario de claves/API credentials; nunca compartir una clave privada de proveedor entre usuarios sin una política administrativa explícita.
- Protección contra fijación de sesión, expiración absoluta e inactividad, y revocación.
- Secretos exclusivamente en variables seguras/secretos de Coolify; rotación documentada.
- Pruebas de autenticación, CSRF, expiración, revocación, rate limit, CORS/proxy y acceso anónimo.

## Secuencia de implementación

A. Crear usuarios, roles, sesiones vinculadas a usuario y bootstrap seguro del primer administrador.
B. Implementar login con usuario/contraseña, cambio y restablecimiento de contraseña por admin, logout y CSRF.
C. Implementar panel/API admin para crear, listar, bloquear, desbloquear y revocar usuarios; impedir bloquear o eliminar al último administrador activo.
D. Añadir `user_id` y restricciones de propietario a conversaciones, memorias, aprendizaje, proyectos, archivos y credenciales; migrar datos antiguos con una política explícita y sin asignaciones silenciosas.
E. Implementar permisos por usuario para categorías/proveedores de modelos, con APIs de pago desactivadas por defecto y validación en el router.
F. Añadir cuotas, presupuestos, límites de concurrencia y auditoría de acciones/consumo.
G. Sustituir la dependencia web de Bearer por sesión de usuario; conservar Bearer solo para tráfico interno autenticado.
H. Añadir pruebas de aislamiento entre dos cuentas, bloqueo con revocación inmediata, permisos de pago, CSRF, rate limit y privilegios admin.
I. Configurar el proxy Nginx de mismo origen, conectar SPA y probar extremo a extremo en staging aislado.

## Consecuencias

- El navegador no necesita conocer el token interno.
- Se evita depender de CORS entre subdominios para el flujo principal.
- El despliegue requiere que Nginx y Core compartan una red privada y que Coolify gestione correctamente los secretos.
- El login no se considerará listo hasta que proxy, CSRF y rate limit estén probados conjuntamente.
- El webhook v3 y la rama `main` permanecen sin cambios.

## Estado actual

Este ADR registra la decisión arquitectónica. No afirma que los controles anteriores ya estén implementados. El backend sigue siendo un prototipo interno y no debe exponerse públicamente.


## Política obligatoria de catálogo y credenciales por usuario

13. Solo el rol `admin` puede buscar, descargar, instalar, actualizar, desinstalar o cambiar la disponibilidad global de modelos. Las rutas de Model Manager deben exigir autorización de administrador en backend; no basta con ocultar botones.
14. Los usuarios normales solo pueden invocar modelos ya instalados y expresamente autorizados para su cuenta. La autorización se comprueba en el AI Router en cada llamada; modelo instalado no equivale a modelo permitido.
15. Las autorizaciones son granulares: capacidad local, proveedor, modelo exacto y categorías de pago/cuota. Denegación por defecto para pago y cuota; un deny más específico prevalece sobre un allow general.
16. Cada usuario puede almacenar sus propias API Keys, cifradas con AEAD y una clave maestra externa a la base de datos (secreto de Coolify), con versionado para rotación. Las claves nunca se devuelven tras guardarse ni aparecen en logs, prompts o respuestas. Cada usuario solo administra sus propias claves.
17. Tener una API Key propia no concede permiso para usar un proveedor: se requieren simultáneamente permiso administrativo, credencial válida y presupuesto/cuota disponible. La revocación del permiso debe impedir nuevas llamadas.
18. El administrador no ve el secreto en claro de las claves personales; puede revocar permisos de proveedor y el acceso de la cuenta. Las credenciales globales administradas por el administrador, si se incorporan en el futuro, serán una clase separada y requerirán concesiones explícitas.
19. Los trabajos de descarga y operaciones destructivas del catálogo son solo de administrador. Los usuarios normales pueden ver exclusivamente los modelos que tienen permitidos (o sus metadatos bloqueados, sin posibilidad de invocarlos).



## Reverse proxy IP trust boundary

- El backend no confía por defecto en `X-Real-IP`: utiliza la dirección del peer TCP inmediato.
- Solo acepta `X-Real-IP` cuando ese peer pertenece a una red incluida explícitamente en `TRUSTED_PROXY_IPS` (lista de IP/CIDR separada por comas), y valida que el valor reenviado sea una IP válida.
- En el VPS, configurar esta variable únicamente después de verificar la IP/red real del proxy Coolify/Traefik y asegurar que el Core no es accesible directamente desde Internet. No añadir rangos amplios por comodidad.


## Android WebView session persistence

The Android app uses the remote HTTPS ClourithAI origin in Capacitor. Authentication remains server-managed: the API issues an opaque, HttpOnly, Secure, SameSite=Strict cookie scoped to `/api/`, plus a CSRF cookie. Capacitor's Android WebView cookie store retains persistent cookies across ordinary app process exits/restarts; the app must not clear WebView cookies on launch or during backgrounding. The backend remains authoritative and rejects expired or revoked sessions.

The current default session lifetime is 12 hours (`AUTH_SESSION_HOURS`, bounded by the backend to 72 hours). Therefore persistence across app restarts is supported, but it does not mean indefinite login: after expiry the user must authenticate again. Do not silently extend the global session lifetime to obtain convenience. A future "remember me" feature should be an explicit user choice backed by a separately reviewed refresh-token/session-rotation design. Logout must call the API logout endpoint and revoke the server-side session.

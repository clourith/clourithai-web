# ADR-001: Autenticación y frontera de seguridad de ClourithAI v4

Estado: aceptada para la implementación de v4; todavía no desplegada.
Fecha: 2027-01-01
Ámbito: rama `v4-architecture`.

## Contexto

El Core API actual protege las rutas con `API_TOKEN` en una cabecera Bearer. Es apropiado como secreto de servicio entre contenedores, pero no como credencial de una SPA: cualquier secreto incluido en JavaScript, HTML o almacenamiento del navegador puede ser extraído. El backend aún no tiene identidad de usuario, sesiones web ni autorización por propietario.

La interfaz actual se sirve desde `app.clourithai.es`. El Core debe permanecer privado y no se debe cambiar el webhook v3 de producción durante esta fase.

## Decisión

Adoptar un patrón de mismo origen con proxy inverso:

1. El navegador se comunica únicamente con rutas relativas bajo `https://app.clourithai.es/api/`.
2. El servidor web de la aplicación (Nginx) reenvía esas rutas al servicio Core por la red privada de contenedores.
3. El Core no se publica directamente en Internet. El puerto 8000 solo es accesible desde la red privada.
4. `API_TOKEN` sigue existiendo únicamente para autenticación servicio-a-servicio, se guarda como secreto en Coolify y nunca se entrega al navegador.
5. La autenticación de la persona se realiza con una contraseña de administrador configurada durante el despliegue y sesiones opacas persistidas en base de datos.
6. La sesión web se transporta en cookie `HttpOnly; Secure; SameSite=Strict`, con expiración limitada y rotación al iniciar sesión.
7. Las operaciones que cambian estado requieren protección CSRF mediante token aleatorio vinculado a la sesión y enviado en una cabecera personalizada. El token CSRF no es una credencial de autenticación.
8. No habrá contraseña predeterminada ni endpoint público de registro. La configuración inicial exige un secreto de administrador fuerte suministrado fuera del repositorio.
9. El backend aplicará límites de intentos de login compartidos entre réplicas mediante almacenamiento persistente, no un contador solo en memoria.
10. Las sesiones podrán revocarse al cerrar sesión, al cambiar la contraseña o al expirar. Se almacenará el hash del identificador de sesión, no el valor de la cookie.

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
- Autorización por propietario antes de habilitar datos de conversaciones, proyectos o memorias entre usuarios. La primera versión será de un único administrador, pero no debe presentar el sistema como multiusuario hasta tener aislamiento real.
- Protección contra fijación de sesión, expiración absoluta e inactividad, y revocación.
- Secretos exclusivamente en variables seguras/secretos de Coolify; rotación documentada.
- Pruebas de autenticación, CSRF, expiración, revocación, rate limit, CORS/proxy y acceso anónimo.

## Secuencia de implementación

A. Añadir entidades persistentes para sesiones y contadores de intentos, con migración Alembic.
B. Añadir login, consulta de sesión, logout y cambio de contraseña con Argon2id.
C. Sustituir la dependencia web de Bearer por sesión de usuario; conservar Bearer solo para tráfico interno autenticado.
D. Añadir CSRF y rate limit persistente, con pruebas automatizadas.
E. Configurar el proxy Nginx de mismo origen y comprobar que el Core no queda publicado.
F. Conectar la SPA usando rutas relativas y `credentials: same-origin`; nunca introducir `API_TOKEN` en el frontend.
G. Ejecutar pruebas de integración en staging aislado antes de cualquier despliegue real.

## Consecuencias

- El navegador no necesita conocer el token interno.
- Se evita depender de CORS entre subdominios para el flujo principal.
- El despliegue requiere que Nginx y Core compartan una red privada y que Coolify gestione correctamente los secretos.
- El login no se considerará listo hasta que proxy, CSRF y rate limit estén probados conjuntamente.
- El webhook v3 y la rama `main` permanecen sin cambios.

## Estado actual

Este ADR registra la decisión arquitectónica. No afirma que los controles anteriores ya estén implementados. El backend sigue siendo un prototipo interno y no debe exponerse públicamente.

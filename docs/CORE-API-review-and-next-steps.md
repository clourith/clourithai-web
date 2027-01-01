# Core API scaffold — revisión y próximos pasos

## Resultado de revisión estática

- El backend es un prototipo interno y no se debe publicar todavía.
- `/healthz` no contiene datos sensibles.
- `/readyz` revela únicamente disponibilidad básica de Ollama; mantenerlo en red privada o protegerlo en el proxy.
- En producción el código falla de forma cerrada si no se configura `API_TOKEN`.
- El token Bearer no debe incluirse en `app.js), HTML ni almacenamiento del navegador. Una SPA pública no puede proteger un secreto estático.
- Antes de conectar el navegador, implementar login y sesiones seguras con cookies HttpOnly/Secure/SameSite o un BFF/server-side proxy. El token de servicio debe permanecer entre contenedores.
- El endpoint de chat no guarda conversaciones todavía; `sessionId` solo se devuelve al cliente.
- El endpoint no transmite streaming todavía; responde cuando Ollama termina.
- El modelo solicitado por el cliente aún no está restringido a una lista permitida. Antes de abrirlo al usuario, validar contra el inventario de modelos instalados para evitar abuso y errores.
- Los logs registran request id, sesión y modelo, pero no el texto del prompt ni la respuesta.

## Bloqueantes antes de staging

1. Añadir autenticación real de usuario y autorización por sesión/proyecto.
2. Añadir persistencia y migraciones PostgreSQL.
3. Añadir lista permitida de modelos y límites de longitud/tiempo/concurrencia.
4. Añadir límites por IP/usuario y protección de abuso.
5. Validar CORS y cookies en el dominio final.
6. Añadir pruebas automáticas para autenticación, validación, timeout y errores de Ollama.
7. Construir imagen y probarla en un entorno separado con Ollama de staging.
8. Revisar logs, healthchecks, backup y rollback.

## Próxima secuencia de desarrollo

A. Configuración, autenticación de usuario y pruebas.
B. Persistencia PostgreSQL con migraciones.
C. Memoria episódica/global/proyecto.
D. Adaptador de compatibilidad con webhook v3.
E. Router de modelos y medición del hardware.
F. Centro de aprendizaje y catálogo de agentes.

No se debe cambiar el dominio ni el webhook de producción durante estos pasos.

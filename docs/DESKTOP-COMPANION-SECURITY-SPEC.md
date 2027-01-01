# Desktop Companion — protocolo y seguridad

Estado: diseño técnico previo a implementación. No desplegado ni instalado.

## 1. Objetivo y límites

Aplicación local para Windows que permite a ClourithAI observar y manejar el equipo con autorización del usuario. El companion es un agente local de capacidades limitadas, no un túnel de escritorio remoto ni una shell abierta.

El proceso del companion se ejecuta con la cuenta estándar del usuario, sin privilegios de administrador por defecto. No instalar un servicio elevado durante la primera fase.

## 2. Componentes

- Desktop Companion: proceso local y bandeja del sistema, con estado de conexión, identidad del dispositivo y botón Detener.
- Control Broker: valida cada orden, comprueba permisos, solicita confirmación y mantiene el estado de la sesión.
- Screen Adapter: captura la pantalla únicamente cuando el usuario o la tarea autorizada lo solicita.
- Input Adapter: teclado y ratón, limitado a una sesión de control activa.
- Browser Adapter: automatización mediante navegador dedicado y perfil separado; no reutiliza sesiones personales ni extrae contraseñas.
- File Adapter: operaciones restringidas a carpetas seleccionadas por el usuario.
- Task Runner: futuro ejecutor aislado para tareas de desarrollo; deshabilitado en la primera versión.

## 3. Emparejamiento del dispositivo

1. El usuario inicia sesión en ClourithAI y elige Añadir mi PC.
2. El backend genera un código de un solo uso, con caducidad breve y uso único.
3. El usuario introduce el código en la aplicación descargada desde el canal oficial.
4. El companion muestra el nombre de la cuenta y el servidor al que se va a vincular; el usuario confirma localmente.
5. El backend registra device_id, propietario, clave pública, fecha de alta y estado.
6. El companion recibe una credencial de dispositivo revocable y obtiene tokens de sesión de corta duración.

No se permite emparejamiento silencioso, códigos reutilizables ni acceso anónimo. La revocación invalida el dispositivo y las sesiones activas.

## 4. Transporte y protocolo de órdenes

- Conexión saliente TLS desde el companion; no requiere abrir puertos entrantes en el PC.
- Autenticación mutua de dispositivo y usuario, con rotación y revocación de credenciales.
- Mensajes versionados y estructurados; nunca ejecutar texto libre recibido como comando.
- Cada orden contiene task_id, session_id, device_id, capability, parámetros tipados, expiración, nonce y política de aprobación.
- El backend valida propietario, permisos, estado de cuenta, estado del dispositivo y autorización de la acción antes de emitir la orden.
- El companion vuelve a validar caducidad, nonce, tipo de acción y permisos locales antes de ejecutarla.
- Respuesta con estado, resultado mínimo necesario y referencia a capturas/artefactos privados cuando proceda.
- Idempotencia para evitar repetir una acción si se reenvía un mensaje.

## 5. Capacidades y permisos

| Capacidad | Alcance inicial |
| --- | --- |
| screen.read | Captura bajo demanda, con indicador visible |
| input.control | Teclado/ratón durante una sesión aprobada |
| browser.control | Navegador dedicado y perfil aislado |
| files.read | Carpetas permitidas explícitamente |
| files.write | Carpetas permitidas; confirmación para sobrescribir |
| app.launch | Lista de aplicaciones permitidas |
| terminal.execute | Desactivado en fase inicial; futuro entorno aislado |
| system.admin | No disponible en el primer lanzamiento |

Los permisos se conceden por dispositivo y usuario. No se heredan permisos globales del administrador para las sesiones personales de otros usuarios.

## 6. Confirmaciones y acciones sensibles

Requieren aprobación explícita justo antes de ejecutarse: instalar o desinstalar software, ejecutar instaladores, elevar privilegios, borrar o sobrescribir archivos, enviar mensajes, publicar contenido, realizar compras, cambiar contraseñas o configuración de seguridad, administrar cuentas, modificar firewall o red, y ejecutar scripts o comandos.

La aprobación debe mostrar qué aplicación, archivo, destino o recurso se modificará y qué efecto se espera. Una aprobación no se reutiliza para otras tareas.

## 7. Parada, desconexión y recuperación

- Botón Detener siempre visible en la interfaz local.
- Atajo local de emergencia configurable.
- Al pulsar detener, se cancelan órdenes pendientes y se libera el control de entrada.
- Si se pierde la conexión, caduca la sesión o cambia el propietario, el companion detiene la secuencia y no ejecuta órdenes en cola.
- No reanudar automáticamente tras reiniciar Windows o recuperar la red.
- El usuario puede revocar el dispositivo desde ClourithAI; la revocación bloquea nuevas órdenes inmediatamente.

## 8. Privacidad

- Mostrar qué pantalla y qué carpetas pueden consultarse.
- No capturar continuamente por defecto; capturas bajo demanda o con consentimiento de sesión.
- No capturar ni transmitir campos de contraseña, gestores de credenciales o ventanas sensibles cuando puedan detectarse de forma fiable.
- No guardar capturas ni contenido de pantalla por defecto; retención explícita y configurable si el usuario decide conservarlas.
- No enviar tokens de navegador, cookies, contraseñas ni secretos al modelo.
- El usuario puede revisar el historial de acciones y eliminar artefactos conforme a la política de retención.

## 9. Distribución y actualizaciones

- Publicar instaladores firmados y actualizaciones verificables.
- Fijar versiones y comprobar firma antes de instalar una actualización.
- Canal estable separado de builds de desarrollo.
- Actualización reversible; no cambiar permisos durante una actualización.
- No descargar ni ejecutar binarios arbitrarios recomendados por agentes o repositorios.

## 10. Pruebas de aceptación

1. Un usuario no puede emparejar ni controlar un dispositivo perteneciente a otra cuenta.
2. Un código expirado, usado o revocado no puede emparejar un dispositivo.
3. Un mensaje repetido no duplica acciones.
4. Una orden caducada o con nonce repetido se rechaza.
5. Desconectar la red detiene la secuencia activa y no reproduce tareas pendientes al reconectar.
6. El botón local Detener libera teclado/ratón y cancela las órdenes.
7. Un usuario sin permiso de archivos no puede leer rutas fuera del alcance permitido.
8. Las acciones sensibles no se ejecutan sin confirmación específica.
9. No se guardan secretos en logs, capturas ni telemetría.
10. Revocar un dispositivo bloquea inmediatamente el control remoto.

## 11. Plan por fases

1. Prototipo Windows: emparejamiento, online/offline, indicador y parada inmediata.
2. Captura de pantalla bajo demanda y envío seguro al chat.
3. Control supervisado de teclado/ratón y navegador dedicado.
4. Lectura/escritura en carpetas seleccionadas y lanzamiento de aplicaciones.
5. Entorno aislado para desarrollo y terminal, tras revisión de seguridad.
6. Soporte macOS/Linux y automatizaciones programadas después de pruebas específicas.

El companion no debe considerarse disponible hasta implementar el cliente, el protocolo, las migraciones, la interfaz de permisos y las pruebas anteriores.
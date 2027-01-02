# ClourithAI Image Studio — implementation plan

## Target
A first-party image-generation workspace inside ClourithAI. The default engine is self-hosted ComfyUI behind the private Docker network; the browser never connects directly to ComfyUI.

## Hardware-aware default
The current VPS has 8 CPU cores, about 24 GB RAM and no NVIDIA GPU. Therefore:
- Do not download FLUX or large SDXL checkpoints automatically.
- Start with a compact Stable Diffusion 1.5-class checkpoint at 512×512, one image per job and conservative CPU concurrency.
- Treat CPU generation as slow/best-effort. Offer a separate GPU worker later without changing the user-facing API.
- Keep model downloads, installs, updates and removals administrator-only. Normal users can only use models explicitly granted to them.

## Provider integration
- ComfyUI is the local inference engine and workflow executor.
- It must remain on an internal network; no public ComfyUI port or unauthenticated UI.
- ClourithAI owns the workflow templates. Users submit prompts and safe parameters, never arbitrary workflow JSON or custom node code.
- Store outputs in private per-user storage, with ownership checks on every preview/download.
- Add queued jobs, cancellation, progress polling, quotas and concurrency limits before enabling generation for multiple users.

## Creative controls
- Text-to-image first; image-to-image and inpainting after the first path is stable.
- Aspect ratios, dimensions, seed, steps and quality presets are bounded server-side.
- Support broad artistic expression and locally installed model variants. Do not promise unrestricted output or bypass legal/safety safeguards.
- Preserve model license and provenance metadata alongside generated files.

## API readiness
`GET /api/v1/images/status` reports whether the configured ComfyUI backend is reachable. It deliberately reports `generation_enabled: false` until reviewed server-owned workflows, private job tracking and file ownership are implemented.

## Rollout gates
1. Deploy only to the isolated v4 staging stack.
2. Add private ComfyUI service and model volume, initially without a public port.
3. Validate one small CPU checkpoint and memory/time consumption.
4. Implement owner-scoped jobs and private output storage.
5. Add the Image Studio UI and admin model catalogue.
6. Run security, concurrency and resource-limit tests before enabling generation.

## CPU runtime decision (January 2027)
The upstream ComfyUI installation documentation explicitly supports CPU-only execution with the `--cpu` flag, and its system requirements describe CPU execution as slower. This confirms that a no-GPU prototype is technically supported, but does not guarantee acceptable latency on this VPS.

- Reference: https://docs.comfy.org/installation/system_requirements
- Reference: https://github.com/Comfy-Org/ComfyUI/blob/master/docs/installation.md
- Initial model candidate: Stable Diffusion v1.5, 512×512, subject to an administrator reviewing the exact checkpoint, its source, checksum and CreativeML OpenRAIL-M terms before download.
- Model card: https://huggingface.co/stable-diffusion-v1-5/stable-diffusion-v1-5

### Container policy
Do not depend on an unverified third-party ComfyUI image tag. Build a reproducible CPU image from the upstream ComfyUI source at a pinned commit, with CPU-only PyTorch dependencies, non-root runtime, read-only application filesystem where practical, and a dedicated writable model/output volume. Pin and scan the base image and Python dependencies. Keep the service on the private staging network only; do not publish port 8188 through Coolify or Traefik.

### CPU acceptance test
Before enabling generation, benchmark one 512×512 image with one worker and bounded steps. Record peak RAM, elapsed time, CPU utilization and output validity. Reject the deployment if it starves Ollama, the API, or n8n, or exceeds configured memory/time limits. The benchmark must run in staging, not production.


## Persistencia de modelos y trabajos (migración 0024)

La migración `0024_image_jobs` introduce dos tablas:

- `image_models`: catálogo de checkpoints locales administrado por el administrador. Cada entrada conserva nombre lógico, nombre de archivo, SHA-256, licencia, procedencia, estado de revisión y estado de instalación. Los modelos nacen deshabilitados y no se consideran utilizables hasta estar revisados, instalados y habilitados.
- `image_jobs`: solicitudes privadas asociadas a un usuario y a un modelo del catálogo. Conserva prompt, prompt negativo, dimensiones acotadas, pasos, semilla, estado, progreso, cancelación y metadatos de salida privada.

Controles de integridad en base de datos:

- Los estados de modelo y trabajo están limitados mediante CHECK constraints.
- Dimensiones: 256–1024 píxeles por lado; pasos: 1–40; progreso: 0–100.
- La clave de idempotencia es única por usuario.
- La salida guarda una clave de almacenamiento privada, no una URL pública.
- La eliminación de un usuario elimina sus trabajos; un modelo referenciado por trabajos no se puede borrar por cascada.
- La migración no descarga checkpoints, no habilita modelos y no enciende la generación.

Implementado en código: endpoints de catálogo solo para administradores, autorización explícita `image_model` por usuario, creación/listado/cancelación de trabajos con comprobación de propiedad, descarga privada por propietario y worker CPU que solo consume una plantilla interna. El worker todavía no se considera validado en ejecución y la generación sigue desactivada hasta instalar un modelo de forma administrativa y superar las pruebas de staging.


## Worker CPU: implementation gate (2027-01-02)

The official ComfyUI documentation confirms that Linux CPU execution is supported with the --cpu flag, but explicitly describes it as slower. The official project does not publish an official Docker image; community images are third-party and are not supported by ComfyUI. Therefore ClourithAI must build its own image from the official source rather than trust an unverified image tag.

Pinned upstream source reviewed for the next build: Comfy-Org/ComfyUI commit 756a14f758682361d57a5332f837080b1624df5f. Do not silently move this pin; updates require review and a rebuild/test.

Official references:
- https://docs.comfy.org/installation/system_requirements (CPU supported via --cpu, slower)
- https://github.com/Comfy-Org/ComfyUI/blob/master/docs/installation.md (manual install and model locations)

### Worker rollout rules

- ComfyUI and the image worker are separate private services; neither publishes a host port or joins the public proxy network.
- API and worker reach ComfyUI only by the internal service DNS name. Public IMAGE_BACKEND_URL remains unset unless the private service is healthy and the staging configuration has been reviewed.
- Worker starts disabled by default. It must not claim queued jobs until both an explicit enable flag and a healthy backend are present.
- The worker may use only an approved ImageModel row whose status is ready, enabled flag is true, checkpoint filename matches the strict catalogue filename rule, and checkpoint SHA-256 matches the recorded digest. No user-supplied path, workflow JSON, custom nodes, or model URL is accepted at execution time.
- The initial server-owned workflow is text-to-image only, one image per job, 512x512, one worker process, bounded steps, and no user-controlled ComfyUI node graph.
- Use PostgreSQL row locking with FOR UPDATE SKIP LOCKED for job claiming. Mark the job running in the same transaction that claims it. The current implementation holds a PostgreSQL session advisory lock for the worker lifetime and checks that connection periodically; if the lock connection is lost, it cancels the active coroutine and exits rather than continuing as a second worker. On startup, jobs left in `running` are marked failed (not retried) to avoid duplicate generation. This is a conservative recovery policy, not a lease/heartbeat system; a bounded lease and heartbeat remain future work if automatic recovery is introduced.
- Poll cancellation and re-check current user/model permissions while the job runs. The worker checks ComfyUI health before claiming a job. Progress reporting is currently coarse (stage-based); websocket-level ComfyUI progress is a later enhancement. A cancellation request must interrupt the active prompt where possible and must never publish a partial file as a completed result.
- Validate output format, dimensions, file size, and image decode before storing. Write to a temporary file under the owner-specific private directory, fsync/close, then atomically rename to images/{owner_id}/{job_id}.png; persist the SHA-256 and exact storage key only after successful validation.
- Download endpoint must continue resolving ownership from the database before touching the filesystem and must reject symlinks/path traversal.
- Container limits must be conservative (single worker, bounded memory/CPU, no GPU assumptions). Measure actual peak RAM and wall time on staging before enabling for users. Existing Ollama/n8n services must not be starved.

### Staging acceptance criteria

1. Build the pinned CPU image from source in CI and scan/test the resulting container.
2. Start the private ComfyUI service with no published ports and verify health only over the internal network.
3. Install no checkpoint automatically. Admin performs a separately authorized model install after license/source/checksum review.
4. Generate one 512x512 test image with a reviewed checkpoint and record elapsed time, peak RSS, CPU use, and output checksum.
5. Verify user A cannot list/download user B's result, cancellation is honored, duplicate idempotency keys do not create extra jobs, and a worker restart safely recovers or fails an interrupted job.
6. Keep generation disabled until every criterion passes. No production deployment is authorized by this document.

## Exclusión mutua y cola de ComfyUI (2027-01-02)

El worker mantiene un advisory lock de sesión PostgreSQL (`pg_try_advisory_lock(731904221)`) durante toda su vida. Un monitor consulta la conexión cada cinco segundos; si deja de responder, cancela la operación que esté esperando y el worker se detiene. Esto reduce el riesgo de que dos workers reclamen trabajos tras una pérdida de conexión.

Antes de reclamar un trabajo, el worker consulta el endpoint privado `/queue` de ComfyUI. Solo considera la cola libre si la respuesta contiene ambas listas (`queue_running` y `queue_pending`) y las dos están vacías. Si la respuesta falta, es inválida o indica actividad, el worker no reclama otro trabajo y vuelve a comprobar más tarde. Esta protección evita que un worker recién iniciado envíe una segunda generación mientras ComfyUI todavía procesa una petición huérfana de un worker anterior.

**Límite pendiente:** no hay todavía un timeout administrativo ni una señal visible específica para una cola que permanezca ocupada o no responda. La conducta actual es deliberadamente fail-closed: puede dejar trabajos en espera hasta que ComfyUI vuelva a informar de una cola vacía. La futura interfaz de administración debe mostrar este motivo y permitir una intervención controlada, sin interrumpir globalmente una generación que pudiera pertenecer a otro proceso.

## Implementación del worker CPU (2027-01-02)

Se ha añadido el primer recorrido de ejecución, aún no habilitado:

- `backend/app/image_worker.py`: worker separado; reclama un único trabajo con `FOR UPDATE SKIP LOCKED`, revalida cuenta, modelo y permiso antes de ejecutar, verifica SHA-256 del checkpoint, crea internamente el grafo T2I, consulta ComfyUI, valida el PNG con Pillow y lo guarda atómicamente bajo `images/{owner_id}/{job_id}.png`.
- El worker no acepta workflows JSON, rutas ni URLs de modelo aportadas por usuarios. Solo acepta checkpoints con nombre de archivo seguro y digest coincidente con el catálogo.
- Revalida permisos durante la generación y solicita `/interrupt` al cancelar o revocar acceso. Si el proceso se reinicia, marca los trabajos que quedaron en estado running como fallidos; no los repite automáticamente para evitar duplicar generación.
- `backend/Dockerfile.image-worker` crea una imagen separada sin listener HTTP. El UID 10001 coincide con el propietario del volumen privado de archivos.
- `docker-compose.yml` incorpora el perfil opcional `image-generation`. ComfyUI y el worker no publican puertos; ComfyUI solo se conecta a una red Docker `internal: true`, y el worker comparte esa red además de la red privada de datos. Límites iniciales: ComfyUI 2 CPU / 8 GiB y worker 1 CPU / 1 GiB.
- Ambos servicios solo existen al activar el perfil. Además, `IMAGE_WORKER_ENABLED` permanece en `false` por defecto. Activar el perfil no habilita por sí solo la generación.
- El volumen de checkpoints es de solo lectura para ComfyUI y para el worker. Aún falta implementar el instalador administrativo de modelos; no se descarga ningún checkpoint ni se puede marcar un modelo como instalado mediante la API actual.
- La validación de progreso es todavía básica (etapa de generación y progreso grueso); no hay streaming de progreso real de ComfyUI en la interfaz.

### Lo que falta antes de la primera imagen real

1. Confirmar que CI pasa con los nuevos tests y la compilación del contenedor worker.
2. Construir y arrancar la imagen ComfyUI CPU en un entorno de staging aislado; hasta ahora solo se ha añadido la receta Docker fijada, no se ha validado una build completa de varios GB.
3. Implementar instalación/revisión/activación de checkpoints exclusivamente por administrador, incluyendo origen, licencia y SHA-256.
4. Configurar `IMAGE_BACKEND_URL=http://comfyui:8188` únicamente en staging, activar el perfil opcional con el worker todavía deshabilitado y comprobar conectividad privada.
5. Ejecutar benchmark 512×512 con un checkpoint revisado; medir RAM pico, CPU y duración, comprobar cancelación, revocación y aislamiento multiusuario.
6. Solo después, decidir si se habilita el worker en staging. Producción y VPS existente permanecen intactos.


## Catálogo e instalación administrativa (2027-01-02)

El panel Image Studio incorpora un flujo inicial de instalación controlado por el administrador:

1. Registrar slug, nombre visible, nombre exacto `.safetensors`, SHA-256 esperado, licencia y URL de procedencia.
2. Calcular el SHA-256 localmente y cargar el checkpoint desde el panel. El backend transmite el archivo por bloques, con límite de 5 GiB, nombre exacto, escritura temporal, hash coincidente y validación estructural del encabezado safetensors antes de moverlo atómicamente al volumen privado.
3. Revisar manualmente origen y licencia; aprobar el modelo. La aprobación no lo activa.
4. Activar el modelo explícitamente y conceder acceso individual a las cuentas que deban utilizarlo. Los permisos pueden revocarse desde el mismo panel.
5. Desactivar un modelo antes de retirar su checkpoint. La retirada exige confirmación y se bloquea si existen trabajos activos.

El volumen `image_models` lo comparte el API con el worker en modo lectura y ComfyUI en modo lectura. Un servicio de inicialización fija permisos de directorio para el UID 10001 del API/worker; los checkpoints quedan legibles pero no modificables por ComfyUI. Nginx permite transferencias API de hasta 5 GiB y desactiva el buffering de la petición para el flujo de subida.

**Limitación deliberada de esta primera versión:** la URL de procedencia se guarda como metadato, pero el servidor todavía no descarga archivos desde Internet. La instalación se realiza subiendo el archivo localmente como administrador. Esto evita que una URL registrada pueda convertirse en una petición SSRF o en una descarga arbitraria del servidor. Una futura descarga remota requerirá un descargador aislado con lista de dominios aprobados, validación de redirecciones, límites de tamaño y verificación del hash.


## Procedencia remota: política de descarga segura

La API ya no acepta una URL arbitraria como procedencia del catálogo. El campo source_url solo admite páginas canónicas HTTPS de huggingface.co, sin credenciales, puertos alternativos, query strings, fragmentos ni rutas directas /resolve/. Esta URL es exclusivamente informativa: no se descarga nada al registrar un modelo.

La descarga remota no se habilitará mediante una petición HTTP genérica desde el proceso API. Antes de implementarla debe existir un descargador separado, invocado solo por una acción explícita del administrador, con estas barreras obligatorias:

- Entrada por identificador de repositorio, revisión inmutable y nombre de archivo .safetensors; nunca una URL libre suministrada por el navegador.
- Allowlist exacta de hosts oficiales necesarios para la entrega de Hugging Face. Cada salto de redirección se valida individualmente; máximo de redirecciones pequeño y sin degradar HTTPS.
- Resolución DNS previa y rechazo de loopback, redes privadas, link-local, multicast, direcciones reservadas y endpoints de metadatos. La conexión TLS debe quedar fijada a la IP pública validada para impedir DNS rebinding entre comprobación y conexión.
- Egress limitado al descargador; API, ComfyUI y workers de inferencia no reciben permisos generales de salida a Internet.
- Límite estricto de bytes, tiempo total y velocidad mínima; descarga a un temporal no ejecutable, cálculo SHA-256 en streaming, comparación obligatoria con el hash que registró el administrador y validación Safetensors antes del movimiento atómico.
- Sin extracción de archivos comprimidos, ejecución de código, plugins, scripts ni carga del checkpoint en el proceso descargador.
- Cualquier error, redirección no permitida, cambio de hash, exceso de tamaño o fallo de validación elimina el temporal y deja el modelo sin instalar.
- El resultado queda en estado pending_review, deshabilitado y sin grants automáticos. La revisión de licencia/origen, aprobación, activación y permisos siguen siendo acciones separadas del administrador.

Hasta que la conexión TLS fijada a la IP validada y el aislamiento de egress estén probados con tests de red, el método admitido sigue siendo la subida local del checkpoint desde el panel de administración. Esta decisión es intencional: no se sacrifica la seguridad del VPS para automatizar una descarga.


## Interfaz de generación y galería privada (2027-01-02)

La interfaz de Image Studio ya dispone de:
- Selector de modelos locales disponibles para la cuenta, usando exclusivamente el endpoint filtrado por permisos.
- Envío de trabajos con clave de idempotencia, prompt, formato y parámetros acotados; no envía prompts a proveedores externos.
- Galería de trabajos propios con estado, etapa, progreso, vista previa privada y descarga PNG.
- Cancelación de trabajos en cola o en ejecución. La galería consulta de nuevo los trabajos activos y detiene el sondeo al salir del módulo.
- La interfaz no habilita controles por el mero hecho de que ComfyUI responda: sigue dependiendo del indicador explícito `generation_enabled` de la API.

La primera versión usa 512×512 como formato estándar; los formatos 3:2 y 2:3 quedan limitados a 768×512 y 512×768. El worker CPU procesa un solo trabajo cada vez y usa el workflow interno fijo.

El formulario también admite un prompt negativo opcional (máximo 2.000 caracteres), enviado al nodo CLIP negativo del workflow fijo. La galería representa el porcentaje disponible en cada trabajo mediante una barra accesible; el valor sigue siendo aproximado porque ComfyUI aún no proporciona progreso granular a la interfaz.

### Criterio de finalización

La implementación de API, catálogo, permisos, cola, worker, interfaz y pruebas automatizadas queda en la rama `v4-architecture`. No se considera puesta en servicio ni se habilita generación real hasta que, en staging aislado, se haya construido y arrancado ComfyUI CPU, se haya instalado y aprobado un checkpoint, se haya activado el worker, y se haya completado una generación real con medición de RAM/tiempo y pruebas de privacidad/cancelación. No se debe cambiar esta barrera a partir de una simple variable de entorno o de la disponibilidad HTTP del motor.


## Checkpoint candidato para la primera prueba (2027-01-02)

Se ha verificado la ficha y los metadatos publicados por Hugging Face para el repositorio oficial de Comfy-Org:

- Repositorio: https://huggingface.co/Comfy-Org/stable-diffusion-1.5
- Archivo candidato compacto: `v1-5-pruned-emaonly-fp16.safetensors`
- Tamaño publicado: aproximadamente 2.13 GB.
- SHA-256 publicado: `e9476a13728cd75d8279f6ec8bad753a66a1957ca375a1464dc63b37db6e3916`
- Licencia declarada en la ficha: `creativeml-openrail-m`.
- Revisión inmutable del archivo consultado: `4aedb17505a15fdb3651f37091bd7a714af88623`.
- URL informativa fijada a esa revisión: https://huggingface.co/Comfy-Org/stable-diffusion-1.5/blob/4aedb17505a15fdb3651f37091bd7a714af88623/v1-5-pruned-emaonly-fp16.safetensors

La ficha también publica una variante de precisión completa de aproximadamente 4.27 GB, con SHA-256 `6ce0161689b3853acaa03779ec93eafe75a02f4ced659bee03f50797806fa2fa`. No se selecciona automáticamente: la variante FP16 es solo el candidato inicial por tamaño y deberá superar la prueba real de carga e inferencia CPU. Si la ruta CPU no soporta correctamente ese checkpoint, se evaluará la variante FP32 antes de activar el módulo.

La licencia CreativeML OpenRAIL-M no equivale a ausencia de condiciones: hay que revisar y conservar sus restricciones de uso y redistribución, y entregar los términos correspondientes a los usuarios cuando proceda.

**Estado:** investigación y verificación de metadatos completadas; no se ha descargado ni instalado el checkpoint. La instalación requiere una acción explícita del administrador en el entorno de staging.


## Validación de integración continua (2027-01-02)

La ejecución de GitHub Actions asociada al commit `22b4d09ab2e69224ae1b5aedd40c0fac14cf2872` ha finalizado correctamente. Se completaron los tests de backend y las validaciones de Compose, JavaScript y scripts; además, CI construyó los contenedores de API, worker de automatización, worker de imágenes, worker de voz, frontend y la imagen ComfyUI CPU fijada. La prueba de arranque de ComfyUI se ejecutó sin acceso a red y también pasó.

Esta validación confirma reproducibilidad de la construcción y arranque básico del contenedor, no una inferencia de Stable Diffusion: el checkpoint sigue sin instalarse y no se ha medido el rendimiento real de generación en el VPS. El worker permanece desactivado por defecto y no se ha desplegado ningún servicio.

Ejecución: https://github.com/clourith/clourithai-web/actions/runs/53291390225


## CI ampliado: readiness y worker singleton (2027-01-02)

La ejecución más reciente, asociada al commit `0b47083e167aef3c43db03d8255da1ec90101f2c`, ha terminado con resultado **success**. Además de los tests y builds anteriores, esta ejecución confirma:

- Suite completa de pytest.
- Pruebas PostgreSQL de reservas concurrentes de modelos y reclamación concurrente de trabajos de automatización.
- Construcción del contenedor ComfyUI CPU fijado desde el código upstream.
- Smoke test de arranque de ComfyUI CPU sin acceso a Internet.
- Validación de configuración Nginx y Compose de staging.

La prueba de readiness ahora exige que el worker real mantenga su advisory lock PostgreSQL, además de que el backend responda y la cola ComfyUI tenga un estado conocido. Una cola desconocida o un worker que no esté vivo no habilitan la generación.

Ejecución: https://github.com/clourith/clourithai-web/actions/runs/53311281339

**Pendiente para declarar el generador operativo:** desplegar únicamente en staging aislado con autorización, instalar el checkpoint tras la revisión administrativa de licencia y hash, y ejecutar una generación 512×512 real midiendo latencia, memoria pico y CPU. La generación real continúa desactivada; esta ejecución CI no equivale a una prueba de inferencia.

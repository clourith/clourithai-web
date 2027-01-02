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

Siguiente puerta de implementación: endpoints de catálogo solo para administradores, autorización explícita `image_model` por usuario, creación/listado/cancelación de trabajos con comprobación de propiedad, y worker que solo consuma plantillas internas. La generación seguirá desactivada hasta que esas piezas y el almacenamiento privado estén probados.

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
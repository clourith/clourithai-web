# Qwen4 on the current ClourithAI VPS (24 GB RAM, CPU only)

**Decision: experimental, not production-ready.** Do not pull the default Ollama Qwen4 package onto the current VPS. A carefully selected GGUF quantization with llama.cpp and the n-gram lookup table memory-mapped from SSD is a plausible experiment, but it has not yet been benchmarked on this host.

## What is actually available in the Qwen4 open-weight family

As of 2027-01-01, the official open-weight Qwen4 release found in the Qwen model catalogue is Qwen4-35B-A3B. It has approximately 35B main parameters, around 3B active per token, a separate ~20.5B n-gram embedding table and an MTP component. It supports text, images and video. Qwen4-Max is a hosted/closed model, not a local download. Do not confuse community quantizations or abliterated fine-tunes with additional official small Qwen4 sizes.

Official sources:
- https://huggingface.co/Qwen/Qwen4-35B-A3B
- https://github.com/QwenLM/Qwen4
- https://ollama.com/library/qwen4

## Current host constraints

Known inventory: 8 vCPU (Intel Xeon Gold 6252), approximately 24 GB host RAM, no NVIDIA GPU. Earlier host diagnostics showed only about 17 GB available while the existing ClourithAI stack was running.

The Ollama catalogue's standard Qwen4 package is about 37 GB; BF16 is about 114 GB. These are not suitable for this machine. The fact that only ~3B parameters are active per token reduces compute, not the need to access the complete expert weights and lookup table.

## Candidate path: llama.cpp + GGUF + disk-backed n-gram table

Recent llama.cpp builds support the Qwen4 GGUF architecture. Community GGUF quantizations split the main weights from the large n-gram lookup table. llama.cpp can memory-map weights and lazily read the lookup table from SSD rather than reserving all of it in RAM.

Recommended experiment order:

1. **IQ2_S / IQ2_XS_S** — lowest-memory experiment; quality loss is substantial and coding/Python reliability may fall. This is the most plausible first load test with existing services consuming RAM.
2. **IQ3_XXS** — better quality and commonly described as the smallest generally recommended quantization, but reported model memory is around 16–17 GiB before allowing comfortable room for the OS, context and the rest of the stack. It is likely too tight while the full VPS stack is running.
3. **IQ3_S / IQ4_XS** — higher quality, but not a safe assumption on this host without a memory test. IQ4_XS is a better target after upgrading to at least 32 GB RAM.
4. **Q4_K_M / UD-Q4_K_M and above** — do not target on the current VPS. The full artifacts are around 35–40 GB and require a substantially larger memory budget.

For an initial CPU-only test, use a small context (2K–4K), no vision projector, one model instance, and the n-gram table on SSD. The relevant llama.cpp settings documented by Qwen4 GGUF publishers are:

```bash
llama-server -m /models/qwen4-main.gguf \
  --load-mode mmap \
  --lazy-mode on \
  -ot per_layer_token_embd=CPU \
  -c 4096
```

The exact GGUF shard names and whether the publisher provides a separate n-gram file must be checked before running. Do not use a command copied from a GPU benchmark without adapting it for CPU-only inference. Keep at least 5–6 GB of practical headroom for the OS, context, runtime and existing services; if the host cannot maintain that headroom, stop the test rather than relying on swap.

## Abliterated / uncensored variants

Community variants such as orcarouter/Qwen4-35B-A3B-abliterated and oblitai/Oblit-Qwen4-35B-A3B-v1.1-Uncensored-GGUF are derived from the same 35B-A3B base. Abliteration does not make the model smaller. Their GGUF quantization and n-gram table have the same fundamental memory problem. Treat claims about refusal removal as publisher-reported results, not an assurance of accuracy or safety.

## Runtime integration decision

- Keep Ollama as the current default runtime for existing models.
- Add llama.cpp as an optional local inference provider for split GGUF/Qwen4 packages; do not silently replace Ollama or break existing model permissions.
- Model Manager must continue to be admin-only for search, download, install, update and removal. Normal users can only use an explicitly granted model.
- Do not let Model Hub treat a model's download size as its required RAM. For GGUF, record main-weight resident estimate, n-gram table disk size, context budget, runtime and tested hardware separately.
- A model is not marked compatible/recommended until it passes an isolated staging load, health check, short chat, tool-call test, memory peak measurement and sustained CPU test.

## Practical verdict for this VPS

A low-bit Qwen4-35B-A3B GGUF using llama.cpp with lazy disk-backed n-gram lookup may be technically loadable, especially IQ2_S/IQ2_XS_S at a short context. It is an experiment, not a dependable everyday model. IQ3_XXS is likely too close to the current available-memory ceiling while ClourithAI services are running. The standard Ollama 37 GB build and Q4 variants are not suitable.

For reliable everyday Qwen4, upgrade to 32 GB RAM minimum (preferably 48–64 GB for Q4 and comfortable context/headroom). A GPU is not strictly required for CPU inference, but 8 CPU cores will likely make generation noticeably slower. No model has been downloaded, and no production runtime or VPS configuration has been changed.

## References

- Official Qwen4 model card: https://huggingface.co/Qwen/Qwen4-35B-A3B
- Official Qwen4 repository: https://github.com/QwenLM/Qwen4
- Ollama package sizes: https://ollama.com/library/qwen4
- GGUF quantization and benchmark tables: https://huggingface.co/Xylolabs/Qwen4-35B-A3B-GGUF
- GGUF disk-backed n-gram / lazy mode guidance: https://hearthscale.com/blog/run-qwen4-locally
- CPU and quantization comparisons: https://stealthmodels.com/quantized/qwen4-35b-a3b
- Abliterated GGUF example: https://huggingface.co/oblitai/Oblit-Qwen4-35B-A3B-v1.1-Uncensored-GGUF

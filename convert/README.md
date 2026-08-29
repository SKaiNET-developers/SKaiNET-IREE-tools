# GGUF -> `.irpa` conversion (I2_S / ternary)

`gguf_to_irpa.py` extracts a GGUF file's I2_S (ternary/BitNet) tensors, repacks each into the
sequential `BITNET_B1_58` payload order with its per-tensor FP32 scale folded into a trailing 4
bytes, and writes them into an IREE parameter archive (`.irpa`) ready for
`iree-compile --iree-opt-import-parameters=<out>.irpa`.

## Why this lives here, not in SKaiNET core

SKaiNET core already owns the eager-exec side of this (`I2sAotConverter`, SKaiNET#1210): GGUF in,
GGUF out, no compiler involved. This tool is the IREE-facing counterpart, and IREE-facing
conversion belongs in the tool that owns the IREE toolchain, not in core — core's own docs already
draw that line for the compile step itself (`iree-compile` is invoked from this repo, never from
SKaiNET core; see `docs/../004-virtual-tensor-layout.adoc` in SKaiNET). Keeping *all*
compiled-target-specific conversion here, not just the invocation, means core stays neutral to
which compiled backend (IREE today, potentially others later) a model is headed for.

**Tradeoff, stated plainly**: `gguf_reader.py`, `i2s.py`, and `irpa_writer.py` reimplement, in
Python, format logic that already exists and is tested in SKaiNET core
(`I2sRepack.kt`/`I2sScale.kt`/`IrpaWriter.kt`). This is deliberate duplication, chosen so this
repo's tools have no dependency on the SKaiNET JVM toolchain and can run standalone. If the two
implementations ever disagree, SKaiNET core's is authoritative — treat a mismatch here as a bug in
this copy, and re-derive from core's source rather than "fixing" core to match.

## Usage

```bash
python3 convert/gguf_to_irpa.py model.gguf model.irpa --layout group_128
```

`--layout` is the bit order the *source* file's I2_S tensors are already in — a property of
whichever converter quantized the model, not recoverable from the bytes:

- `group_128` (default) — BitNet.cpp's x86/AVX pipeline. The common case for published GGUFs.
- `group_64` — BitNet.cpp's ARM/NEON pipeline.
- `sequential` — NeoGPU's `convert_bitnet_to_gguf.py`. Already the target order; conversion here
  mainly folds in the scale.

The per-tensor scale is resolved the same way SKaiNET core's loader resolves it: a trailer (the
4 bytes right after the payload) or a companion `<name>_scale` tensor, whichever `--layout`
implies should be tried first, falling back to the other if the first is absent/invalid.

## Scope

This tool only extracts I2_S tensors into the archive. A real model's other weights (Q4_K, F16
embeddings, etc.) and its StableHLO graph are a separate concern, authored by whatever produces
the `.mlir` this archive's entries are referenced from
(`#flow.parameter.named<"scope"::"key">` — SKaiNET core's own export when the model started life
there, or hand-written for a standalone test; see `../verify/verify-vmfb.sh` for the shape of a
minimal one). It does not attempt to reconstruct a full model export.

## Testing

Stdlib `unittest` only — no pip dependency:

```bash
make test-convert
# or directly:
cd convert && python3 -m unittest test_gguf_to_irpa -v
```

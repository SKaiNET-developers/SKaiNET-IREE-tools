# SKaiNET-IREE-toolchain

One home for all dockerized [IREE](https://iree.dev) tooling used across SKaiNET projects.
Consolidates 6 previously scattered per-repo Dockerfiles (whisper, moonshine, embedder,
KMP, conformance, coral) into a pinned, hierarchical image family.

> This repo was formerly **SKaiNET-build-tools** (CUDA-only compile image + Python CLI,
> renamed — the old URL redirects here). That v1 design is preserved in git history; its
> CUDA image lives on, fixed and pinned, as `docker/compiler/Dockerfile.cuda`, and its
> Python CLI is replaced by `bin/iree-run` + the images' subcommand entrypoints.

**Local builds only** — no registry, no `latest` tags. `versions.env` is the single source
of truth for every pin:

```
IREE_VERSION=3.11.0   # pip pin AND git tag v3.11.0
NDK_VERSION=r27c
ANDROID_API=29
```

## Images

| Image | What | Build |
|---|---|---|
| `skainet/iree-compiler:3.11.0` | Pinned `iree-compile` + host `iree-run-module` (pip) + clang/lld for Android system-.so linking | `make compiler` |
| `skainet/iree-compiler:3.11.0-cuda` | Same, on nvidia/cuda 12.4.1 for GPU-enabled host compiles | `make cuda` |
| `skainet/iree-android:3.11.0` | IREE **runtime source tree** + NDK r27c; cross-builds JNI `.so`s, `iree-run-module`, static-lib SDKs for `arm64-v8a` / `armeabi-v7a` | `make android` |
| `skainet/iree-linux-arm64:3.11.0` | IREE **runtime source tree** for glibc Linux ARM64 boards; builds `iree-run-module` / `iree-benchmark-module`, static-lib SDKs and the upstream license set — the native, no-Python counterpart of the `iree-base-runtime` wheel | `make linux-arm64` |
| `skainet/iree-dev:3.11.0` | Full-submodule source tree (compiler buildable) — vendor base, huge, opt-in | `make dev` |

Every image bakes `ENV IREE_VERSION` (+`NDK_VERSION`) and OCI labels — read pins from the
image (`docker run --rm --entrypoint sh skainet/iree-compiler:3.11.0 -c 'echo $IREE_VERSION'`),
never by scraping a Dockerfile.

## Quickstart

```bash
make compiler android

# Compile MLIR → vmfb (CWD mounted at /work):
bin/iree-run compiler compile-vulkan model.mlir --out model.vmfb          # Mali valhall4
bin/iree-run compiler compile-cpu model.mlir --target arm64               # Android CPU, system-.so linked

# Portable Vulkan and Linux AArch64 CPU, preserving StableHLO/precision flags:
bin/iree-run compiler compile-vulkan model.mlir --target generic \
  --iree-input-type=stablehlo --iree-input-demote-f32-to-f16=false
bin/iree-run compiler compile-cpu model.mlir --target linux-arm64 \
  --iree-input-type=stablehlo

# Cross-build a JNI .so against the IREE runtime (CWD at /src, result in ./out):
bin/iree-run android build-so arm64-v8a --name skainet_embedder \
  --src /src/skainet_embedder_jni.c --vulkan

# On-device tools:
bin/iree-run android build-runtime arm64-v8a --vulkan
bin/iree-run android deploy arm64-v8a model.vmfb

# Native runtime tools for a glibc Linux ARM64 board (no Python on the target);
# result in ./out: iree-run-module-linux-arm64, licenses/, iree-runtime-build.json:
bin/iree-run linux-arm64 build-runtime --vulkan
bin/iree-run linux-arm64 export-sdk --vulkan        # headers+static libs for C-ABI/JNI workers
```

`bin/iree-run` auto-builds a missing image and applies the standard mounts. Run bare
subcommand-less containers for built-in help: `docker run --rm skainet/iree-android:3.11.0`.

`compile-vulkan --target generic` omits the Mali-specific target option and uses
IREE's portable Vulkan defaults. It does not prove compatibility or performance
on a particular GPU; compile and execute the actual workload on the intended
device. The existing default remains `valhall4`, also configurable through
`VULKAN_TARGET`.

`compile-cpu --target linux-arm64` uses the `aarch64-unknown-linux-gnu` triple,
generic CPU code generation and the embedded ELF loader. The existing `arm64`
and `arm32` options continue to target Android. `--cpu` can select a CPU explicitly.

Both wrappers forward extra compiler arguments exactly, including arguments with
spaces. An optional `--` ends wrapper-option parsing. Unsupported compiler flags
now fail in `iree-compile` instead of being silently discarded. Use a rebuilt
compiler image to pick up entrypoint changes; the IREE version pin is unchanged.

## Cache convention

Android and Linux ARM64 runtime builds reuse warm CMake trees via two mounts, handled
by `bin/iree-run`:

```
${IREE_CACHE:-$HOME/.cache/skainet-iree/<IREE_VERSION>}/build-host  → /iree/build-host
${IREE_CACHE:-...}/build-<abi>                                      → /iree/build-<abi>
${IREE_CACHE:-...}/build-linux-arm64                                → /iree/build-linux-arm64
```

The cache root is versioned so an IREE bump can never poison caches. Pre-migration warm
caches keep working: `IREE_CACHE=$HOME/whisper_iree_cache bin/iree-run android …`
(identical internal paths).

## Host portability

Everything here runs the same from a macOS laptop (Apple Silicon: arm64 containers,
native aarch64 builds) and from a Linux box (amd64: the linux-arm64 image cross-compiles
with the distro GNU toolchain; arm64: native). The linux-arm64 entrypoint validates the
warm `build-host` cache by ELF machine and rebuilds it when the cache came from a host
of another architecture, so moving a checkout or cache between machines cannot poison a
build. Outputs land in `./out` **on the host**; deploying to a glibc Linux ARM64 board
(an Arduino UNO Q-class SBC, or the CPU side of a Synaptics Astra board) is a plain
`scp out/iree-run-module-linux-arm64 user@board:` — no adb, no Python, no container on
the board.

## Conversion

`convert/gguf_to_irpa.py` extracts a GGUF's I2_S (ternary/BitNet) tensors into a `.irpa`
parameter archive ready for `iree-compile --iree-opt-import-parameters=`. Pure Python, stdlib
only, no dependency on the SKaiNET JVM toolchain — see [convert/README.md](convert/README.md)
for the rationale (why IREE-facing conversion lives here, not in SKaiNET core) and usage.

## iOS

Not dockerizable: the Apple SDK/Xcode toolchain only runs on macOS and its license forbids
redistribution in a Linux container. Use `scripts/build-ios-runtime.sh` on a Mac — it shares
the same `versions.env` pin and runtime-only source layout. Compiling vmfbs *for* iOS still
works in the Linux `iree-compiler` image; only the runtime link step needs the Mac.

## Vendor layers

Proprietary or fork-based toolchains (e.g. Synaptics Torq) live in their own repos
and layer on these bases — the guaranteed contract is in
[docs/VENDOR_LAYERS.md](docs/VENDOR_LAYERS.md).

## Verification

```bash
make verify
```

`make verify-cli` runs the wrapper argument/target regression tests with a local
fake compiler; it needs Python 3 and Bash but no Docker image or model files.

- `verify/verify-vmfb.sh` — compiles + runs a StableHLO module with the compiler image and
  checks the numeric result and the baked version pin.
- `verify/verify-embedder-so.sh` — rebuilds `libskainet_embedder.so` (both ABIs) with the
  android image and compares ELF header, `NEEDED`/`SONAME`, exported symbol set, and size
  (±5 %) against the binaries committed in `skainet-embedder-android`.

## Version bump procedure

1. Edit `versions.env`.
2. `make all` (new tags appear; old tags remain for rollback).
3. `make verify`.
4. Recompile all vmfbs whose runtime moves across an IREE bytecode version boundary
   (e.g. 3.7.x ↔ 3.11.0 is v15 ↔ v17 — old modules are rejected at load with
   `bytecode version mismatch; runtime supports X.Y, module has X.Y`).
5. Rebuild every checked-in runtime `.so` that must load the new modules against the new
   `skainet/iree-android:<ver>` (e.g. `libskainet_iree_redecode.so` in SKaiNET-transformers
   `llm-runtime/iree-android`), and ship it together with the modules it must match.

### Candidate (nightly) pins

IREE publishes nightly pre-releases as GitHub releases (`iree-3.12.0rcYYYYMMDD`), with wheels on
<https://iree.dev/pip-release-links.html> — never on PyPI. To build the image family on a candidate:

```
IREE_VERSION=3.12.0rc20260903
IREE_PIP_FIND_LINKS=https://iree.dev/pip-release-links.html
IREE_GIT_REF=iree-3.12.0rc20260903
```

The image tags carry the full candidate string (`skainet/iree-compiler:3.12.0rc20260903`), so a
candidate never shadows a stable tag and the previous stable images stay usable side by side.
A candidate pin is temporary: replace it with the stable version the week it lands on PyPI, and
recompile (step 4) if the bytecode version moved. Why one might need a candidate: 3.11.0's SPIR-V
backend cannot lower a fused gather + reduce + select dispatch (`failed to legalize operation
'vector.step'`, iree-org/iree#24035) — the token-embedding lookup of every LLM graph. iree-org/iree#24046
(2026-04-08) fixed that specific error, but as of `iree-3.12.0rc20260903` the same dispatch fails one
step later (`failed to legalize operation 'memref.alloc' : memref<1xindex, #spirv.storage_class<Workgroup>>`),
so the pin here stays on 3.11.0 and LLM graphs keep the embedding gather on the host for Vulkan.
`make verify` reports whether the pinned compiler compiles that dispatch, so a future bump shows
the state of this gap without a manual test.

Bytecode boundary measured for 3.11.0 → 3.12.0rc: modules compiled by the candidate need the `hal`
VM module at version 7; the 3.11.0 runtime provides 6 (`required module 'hal' version mismatch;
have 6 but require 7`), so step 5 above is mandatory for that bump.

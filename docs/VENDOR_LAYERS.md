# Vendor-layer contract

Vendor-specific images live in **their own repos** and build `FROM` the shared base
images. This mirrors the SKaiNET split between the hardware-agnostic core and
[SKaiNET-embedded-vendors](https://github.com/SKaiNET-developers/SKaiNET-embedded-vendors)'
`TargetOptimizers` plugins.

## What `skainet/iree-android:<ver>` guarantees

- `/iree` — IREE source tree at git tag `v<ver>`, **runtime submodules initialized**
  (`third_party/llvm-project`, `torch-mlir`, `stablehlo` are skipped), `tools/CMakeLists.txt`
  unmodified at image-build time.
- Env: `ANDROID_NDK=/opt/android-ndk` (symlink to the versioned NDK dir), `ANDROID_API`,
  `IREE_VERSION`, `NDK_VERSION`.
- Cache mount points: `/iree/build-host` and `/iree/build-<abi>`. Entrypoints skip the
  host-tools build when a warm `/iree/build-host/tools/iree-c-embed-data` exists.
- On PATH: `cmake`, `ninja`, `clang`, `lld`, `git`, `python3`, `adb`.

## What `skainet/iree-linux-arm64:<ver>` guarantees

- `/iree` — IREE source tree at git tag `v<ver>`, **runtime submodules initialized**
  (same subset as the android image), unmodified at image-build time.
- Env: `IREE_VERSION`, `TARGET_TRIPLE=aarch64-linux-gnu`.
- Builds are host-portable: native compilers on arm64 Docker hosts (e.g. Apple Silicon),
  the distro GNU `aarch64-linux-gnu` cross toolchain on amd64 Linux hosts. Both produce
  aarch64 **glibc** ELF binaries for Linux ARM64 boards.
- Cache mount points: `/iree/build-host` and `/iree/build-linux-arm64`. The host-tools
  cache is validated by ELF machine and rebuilt when it was produced on a host of
  another architecture, so a cache that survives a macOS↔Linux move cannot poison builds.
- On PATH: `cmake`, `ninja`, `clang`, `lld`, `git`, `python3`, `file` (plus
  `aarch64-linux-gnu-gcc`/`g++` on amd64 hosts).
- `build-runtime` additionally emits `licenses/` (the IREE LICENSE and every initialized
  runtime submodule's license text) and `iree-runtime-build.json` (versions, git commit,
  HAL drivers, per-file SHA-256) — consumers staging the binaries take notice texts and
  provenance from there.

## What `skainet/iree-dev:<ver>` adds

- **Full** submodule tree at `/opt/iree` — `iree-compile` can be built from source
  (required for compiler/HAL plugins).
- `ccache`.

## Known vendor layers

| Vendor | Repo | Base | Notes |
|---|---|---|---|
| whisper-apk | `SKaiNET-whisper` | `FROM skainet/iree-android:<ver>` | Adds Temurin JDK 21 + Android SDK to build the APK. |
| coral / gemma toolchains | coral workspaces | `FROM skainet/iree-compiler:<ver>` | Add pip extras (onnx, numpy, librosa, soundfile, webrtcvad / numpy). |
| Synaptics Torq (SL2610) | SKaiNET-embedded-vendors `synaptics-torq/` | **does not inherit** | Torq ships a *forked* IREE compiler (`torq-compiler` wheel); its vmfbs are intentionally incompatible with stock IREE (stock 3.11.0 vmfbs are rejected on the board with "required module features [Ch] are not available"). Sharing a base image would imply an interop that doesn't exist. Alignment is **by convention**: the `torq-toolchain.lock` mechanism (`COMPILER_ID`, `BOARD_RUNTIME_VERSION`) pins its own toolchain the way `versions.env` pins ours. Future Torq docker tooling belongs in SKaiNET-embedded-vendors, not here. The board's own Linux is aarch64 glibc, so stock runtime tools from `skainet/iree-linux-arm64` are the intended vehicle for **CPU-side** stock-vmfb checks on Astra hardware (unverified until the pending vendor image update lands); the NPU lane stays with the forked toolchain. |

## Rules for vendor images

1. Never mutate `/iree` outside `build-*` dirs in a way that survives into derived layers —
   downstream caching assumes a pristine tree.
2. Read the pin from `$IREE_VERSION` (baked env), never hardcode it.
3. If you override the NDK, re-point the `ANDROID_NDK` symlink and set `NDK_VERSION`
   so the override is visible in `docker inspect`.

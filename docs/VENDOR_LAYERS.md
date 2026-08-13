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

## What `skainet/iree-dev:<ver>` adds

- **Full** submodule tree at `/opt/iree` — `iree-compile` can be built from source
  (required for compiler/HAL plugins).
- `ccache`.

## Known vendor layers

| Vendor | Repo | Base | Notes |
|---|---|---|---|
| whisper-apk | `SKaiNET-whisper` | `FROM skainet/iree-android:<ver>` | Adds Temurin JDK 21 + Android SDK to build the APK. |
| coral / gemma toolchains | coral workspaces | `FROM skainet/iree-compiler:<ver>` | Add pip extras (onnx, numpy, librosa, soundfile, webrtcvad / numpy). |
| Synaptics Torq (SL2610) | SKaiNET-embedded-vendors `synaptics-torq/` | **does not inherit** | Torq ships a *forked* IREE compiler (`torq-compiler` wheel); its vmfbs are intentionally incompatible with stock IREE (stock 3.11.0 vmfbs are rejected on the board with "required module features [Ch] are not available"). Sharing a base image would imply an interop that doesn't exist. Alignment is **by convention**: the `torq-toolchain.lock` mechanism (`COMPILER_ID`, `BOARD_RUNTIME_VERSION`) pins its own toolchain the way `versions.env` pins ours. Future Torq docker tooling belongs in SKaiNET-embedded-vendors, not here. |

## Rules for vendor images

1. Never mutate `/iree` outside `build-*` dirs in a way that survives into derived layers —
   downstream caching assumes a pristine tree.
2. Read the pin from `$IREE_VERSION` (baked env), never hardcode it.
3. If you override the NDK, re-point the `ANDROID_NDK` symlink and set `NDK_VERSION`
   so the override is visible in `docker inspect`.

#!/usr/bin/env bash
# iOS IREE runtime build — macOS ONLY, no docker.
#
# The Apple SDK/Xcode toolchain runs only on macOS and its license forbids redistribution
# inside a Linux container, so unlike the Android runtime this cannot be dockerized.
# This script shares the same versions.env pin and the same runtime-only source layout
# as skainet/iree-android; iree-compile FOR iOS targets still runs in the Linux
# skainet/iree-compiler image — only this runtime link step needs a Mac.
#
#   ./scripts/build-ios-runtime.sh [build-dir]
#
# Output: <build-dir>/lib/libiree_runtime_unified.a (+ headers) for device arm64.
set -euo pipefail

[ "$(uname -s)" = "Darwin" ] || { echo "This script requires macOS (Xcode toolchain)."; exit 1; }
xcode-select -p >/dev/null || { echo "Xcode command-line tools required (xcode-select --install)."; exit 1; }

HERE="$(cd "$(dirname "$0")/.." && pwd)"
# shellcheck source=/dev/null
source "$HERE/versions.env"

WORK="${1:-$HOME/.cache/skainet-iree/$IREE_VERSION/ios}"
SRC="$WORK/iree"
mkdir -p "$WORK"

if [ ! -d "$SRC/.git" ]; then
  git clone --depth 1 --branch "v${IREE_VERSION}" https://github.com/iree-org/iree.git "$SRC"
  git -C "$SRC" \
      -c submodule.third_party/llvm-project.update=none \
      -c submodule.third_party/torch-mlir.update=none \
      -c submodule.third_party/stablehlo.update=none \
      submodule update --init --depth 1 --jobs 4
fi

# Host codegen tools first (same pattern as the android image).
if [ ! -x "$SRC/build-host/tools/iree-c-embed-data" ]; then
  cmake -G Ninja -B "$SRC/build-host" -S "$SRC" -DCMAKE_BUILD_TYPE=Release \
    -DIREE_BUILD_COMPILER=OFF -DIREE_BUILD_TESTS=OFF -DIREE_BUILD_SAMPLES=OFF \
    -DIREE_HAL_DRIVER_DEFAULTS=OFF -DIREE_HAL_DRIVER_LOCAL_TASK=ON -DIREE_HAL_DRIVER_LOCAL_SYNC=ON
  cmake --build "$SRC/build-host" --target iree-flatcc-cli iree-c-embed-data
fi

# Device cross build: local-task/local-sync CPU + Metal HAL.
cmake -G Ninja -B "$SRC/build-ios-arm64" -S "$SRC" \
  -DCMAKE_SYSTEM_NAME=iOS \
  -DCMAKE_OSX_ARCHITECTURES=arm64 \
  -DCMAKE_OSX_DEPLOYMENT_TARGET=14.0 \
  -DIREE_HOST_BIN_DIR="$SRC/build-host/tools" \
  -DCMAKE_BUILD_TYPE=Release \
  -DIREE_BUILD_COMPILER=OFF -DIREE_BUILD_TESTS=OFF -DIREE_BUILD_SAMPLES=OFF \
  -DIREE_HAL_DRIVER_DEFAULTS=OFF -DIREE_HAL_DRIVER_LOCAL_TASK=ON -DIREE_HAL_DRIVER_LOCAL_SYNC=ON \
  -DIREE_HAL_DRIVER_METAL=ON \
  -DIREE_HAL_EXECUTABLE_LOADER_DEFAULTS=OFF \
  -DIREE_HAL_EXECUTABLE_LOADER_EMBEDDED_ELF=ON \
  -DIREE_HAL_EXECUTABLE_LOADER_SYSTEM_LIBRARY=ON \
  -DIREE_HAL_EXECUTABLE_PLUGIN_DEFAULTS=OFF \
  -DIREE_ENABLE_THREADING=ON -DIREE_ENABLE_WERROR=OFF

cmake --build "$SRC/build-ios-arm64" --target iree_runtime_unified

DEST="$WORK/sdk-ios-arm64"
rm -rf "$DEST"; mkdir -p "$DEST/lib" "$DEST/include"
find "$SRC/build-ios-arm64" -name '*.a' -exec cp {} "$DEST/lib/" \;
(cd "$SRC/runtime/src" && find iree -name '*.h' -exec rsync -R {} "$DEST/include/" \;)
echo "==> iOS runtime SDK at $DEST ($(find "$DEST/lib" -name '*.a' | wc -l | tr -d ' ') archives)"
echo "    Wrap into an XCFramework with xcodebuild -create-xcframework as needed."

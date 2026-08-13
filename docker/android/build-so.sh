#!/usr/bin/env bash
# Cross-build a JNI shared library against the IREE runtime for one Android ABI.
# Generalization of skainet-embedder-android's build-embedder-iree.sh and
# skainet-whisper-android's build-whisper-iree.sh.
#
#   build-so.sh <armeabi-v7a|arm64-v8a> --name <lib> --src /src/<jni>.c [--vulkan] [--api N]
#               [--link <extra-iree-target>]… [--cmake -DEXTRA=…]…
#
# --link appends extra IREE CMake targets between iree_runtime_unified and log/dl/m
# (e.g. --link iree_modules_io_parameters_parameters for .irpa weight loading).
#
# Expects: source mounted under /src, output dir mounted at /out.
# Cache: mount /iree/build-host and /iree/build-<abi> to skip the host-tools build
# and warm the cross build (see README cache convention).
set -euo pipefail

ABI="${1:?usage: build-so.sh <armeabi-v7a|arm64-v8a> --name <lib> --src <file.c> [--vulkan]}"
shift
NAME=""; SRCS=(); VULKAN="OFF"; API="${ANDROID_API:-29}"; EXTRA_CMAKE=(); EXTRA_LINKS=()
while [ $# -gt 0 ]; do
  case "$1" in
    --name) NAME="$2"; shift 2 ;;
    --src) SRCS+=("$2"); shift 2 ;;
    --vulkan) VULKAN="ON"; shift ;;
    --api) API="$2"; shift 2 ;;
    --cmake) EXTRA_CMAKE+=("$2"); shift 2 ;;
    --link) EXTRA_LINKS+=("$2"); shift 2 ;;
    *) echo "unknown arg: $1"; exit 2 ;;
  esac
done
[ -n "$NAME" ] && [ "${#SRCS[@]}" -gt 0 ] || { echo "--name and --src are required"; exit 2; }

SRC=/iree
mkdir -p /out

# 1. Host codegen tools (flatcc + iree-c-embed-data for the Vulkan builtin shaders).
#    Built once, reused across ABIs via the /iree/build-host cache mount.
if [ ! -x "$SRC/build-host/tools/iree-c-embed-data" ]; then
  cmake -G Ninja -B "$SRC/build-host" -S "$SRC" -DCMAKE_BUILD_TYPE=Release \
    -DIREE_BUILD_COMPILER=OFF -DIREE_BUILD_TESTS=OFF -DIREE_BUILD_SAMPLES=OFF \
    -DIREE_HAL_DRIVER_DEFAULTS=OFF -DIREE_HAL_DRIVER_LOCAL_TASK=ON -DIREE_HAL_DRIVER_LOCAL_SYNC=ON
  cmake --build "$SRC/build-host" --target iree-flatcc-cli iree-c-embed-data
fi

# 2. Inject the library target into the IREE tools build (guarded, idempotent).
SRC_LIST=""
for s in "${SRCS[@]}"; do
  cp "$s" "$SRC/tools/$(basename "$s")"
  SRC_LIST="$SRC_LIST \"\${CMAKE_CURRENT_SOURCE_DIR}/$(basename "$s")\""
done
LINKS="iree_runtime_unified${EXTRA_LINKS[@]:+ ${EXTRA_LINKS[*]}} log dl m"
MARK="# >>> skainet-build-so:$NAME"
if ! grep -qF "$MARK" "$SRC/tools/CMakeLists.txt"; then
cat >> "$SRC/tools/CMakeLists.txt" <<CM
$MARK
add_library($NAME SHARED$SRC_LIST)
target_link_libraries($NAME PRIVATE $LINKS)
target_include_directories($NAME PRIVATE
  "\${IREE_SOURCE_DIR}/runtime/src" "\${IREE_BINARY_DIR}/runtime/src")
target_link_options($NAME PRIVATE "-Wl,-z,max-page-size=16384")
# <<< skainet-build-so:$NAME
CM
fi

# 3. Cross-configure. local-task + local-sync CPU drivers; Vulkan optional.
#    Both executable loaders: embedded-ELF AND system-library (the latter is required on
#    32-bit ARM — llvm-cpu leaks an __aeabi_unwind_cpp_pr0 import the embedded loader
#    rejects). -Wno-c++11-narrowing + WERROR off: futex.h narrowing on armeabi-v7a.
cmake -G Ninja -B "$SRC/build-$ABI" -S "$SRC" \
  -DCMAKE_TOOLCHAIN_FILE="$ANDROID_NDK/build/cmake/android.toolchain.cmake" \
  -DANDROID_ABI="$ABI" -DANDROID_PLATFORM="android-$API" \
  -DIREE_HOST_BIN_DIR="$SRC/build-host/tools" \
  -DCMAKE_BUILD_TYPE=Release \
  -DIREE_BUILD_COMPILER=OFF -DIREE_BUILD_TESTS=OFF -DIREE_BUILD_SAMPLES=OFF \
  -DIREE_HAL_DRIVER_DEFAULTS=OFF -DIREE_HAL_DRIVER_LOCAL_TASK=ON -DIREE_HAL_DRIVER_LOCAL_SYNC=ON \
  -DIREE_HAL_DRIVER_VULKAN="$VULKAN" \
  -DIREE_HAL_EXECUTABLE_LOADER_DEFAULTS=OFF \
  -DIREE_HAL_EXECUTABLE_LOADER_EMBEDDED_ELF=ON \
  -DIREE_HAL_EXECUTABLE_LOADER_SYSTEM_LIBRARY=ON \
  -DIREE_HAL_EXECUTABLE_PLUGIN_DEFAULTS=OFF \
  -DIREE_ENABLE_THREADING=ON -DIREE_ENABLE_WERROR=OFF \
  -DCMAKE_CXX_FLAGS="-Wno-c++11-narrowing" \
  "${EXTRA_CMAKE[@]}"

cmake --build "$SRC/build-$ABI" --target "$NAME"

LIB=$(find "$SRC/build-$ABI" -name "lib$NAME.so" -type f | head -1)
[ -n "$LIB" ] || { echo "ERROR: lib$NAME.so not produced"; exit 1; }
cp "$LIB" "/out/lib$NAME.so"
"$ANDROID_NDK"/toolchains/llvm/prebuilt/linux-x86_64/bin/llvm-strip "/out/lib$NAME.so" || true
echo "built:"; ls -la /out/lib$NAME.so

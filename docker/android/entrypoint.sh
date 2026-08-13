#!/usr/bin/env bash
# Subcommand entrypoint for skainet/iree-android.
set -euo pipefail

SRC=/iree
DEVICE="${ADB_DEVICE:-localhost:5555}"
REMOTE=/data/local/tmp

# Host codegen tools, built once; skipped when a warm /iree/build-host cache is mounted.
ensure_host_tools() {
  if [ ! -x "$SRC/build-host/tools/iree-c-embed-data" ]; then
    cmake -G Ninja -B "$SRC/build-host" -S "$SRC" -DCMAKE_BUILD_TYPE=Release \
      -DIREE_BUILD_COMPILER=OFF -DIREE_BUILD_TESTS=OFF -DIREE_BUILD_SAMPLES=OFF \
      -DIREE_HAL_DRIVER_DEFAULTS=OFF -DIREE_HAL_DRIVER_LOCAL_TASK=ON -DIREE_HAL_DRIVER_LOCAL_SYNC=ON
    cmake --build "$SRC/build-host" --target iree-flatcc-cli iree-c-embed-data
  fi
}

configure_abi() {  # $1 = abi, $2 = vulkan ON|OFF
  local ABI="$1" VULKAN="$2" API="${ANDROID_API:-29}"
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
    -DCMAKE_CXX_FLAGS="-Wno-c++11-narrowing"
}

cmd="${1:-help}"
[ $# -gt 0 ] && shift

case "$cmd" in

  build-so)
    exec build-so.sh "$@"
    ;;

  build-runtime)
    # build-runtime <abi> [--vulkan] — cross-build iree-run-module + iree-benchmark-module → /out
    ABI="${1:?usage: build-runtime <armeabi-v7a|arm64-v8a> [--vulkan]}"
    shift
    VULKAN="OFF"
    [ "${1:-}" = "--vulkan" ] && VULKAN="ON"
    mkdir -p /out
    ensure_host_tools
    configure_abi "$ABI" "$VULKAN"
    cmake --build "$SRC/build-$ABI" --target iree-run-module iree-benchmark-module
    STRIP="$ANDROID_NDK"/toolchains/llvm/prebuilt/linux-x86_64/bin/llvm-strip
    for t in iree-run-module iree-benchmark-module; do
      BIN=$(find "$SRC/build-$ABI" -name "$t" -type f | head -1)
      [ -n "$BIN" ] || { echo "WARN: $t not built"; continue; }
      cp "$BIN" "/out/$t-$ABI"
      "$STRIP" "/out/$t-$ABI" || true
      echo "built: /out/$t-$ABI  ($(file "/out/$t-$ABI" 2>/dev/null | cut -d: -f2-))"
    done
    ;;

  export-android-sdk)
    # export-android-sdk <abi> [--vulkan] — flat headers + static libs SDK → /out/sdk-<abi>/
    # (successor of iree-android-arm64's /opt/iree-android/sdk export; consumers link
    # against these from their own JNI CMake instead of building inside this image)
    ABI="${1:?usage: export-android-sdk <armeabi-v7a|arm64-v8a> [--vulkan]}"
    shift
    VULKAN="OFF"
    [ "${1:-}" = "--vulkan" ] && VULKAN="ON"
    DEST="/out/sdk-$ABI"
    ensure_host_tools
    configure_abi "$ABI" "$VULKAN"
    cmake --build "$SRC/build-$ABI" --target iree_runtime_unified
    rm -rf "$DEST"; mkdir -p "$DEST/include" "$DEST/lib"
    find "$SRC/build-$ABI" -name '*.a' -exec cp {} "$DEST/lib/" \;
    (cd "$SRC/runtime/src" && find iree -name '*.h' -exec cp --parents {} "$DEST/include/" \;)
    (cd "$SRC/build-$ABI/runtime/src" && find iree -name '*.h' -exec cp --parents {} "$DEST/include/" \; 2>/dev/null || true)
    echo "==> $DEST: $(find "$DEST/lib" -name '*.a' | wc -l) archives, headers under include/iree"
    ;;

  deploy)
    # deploy <abi> [vmfb…] — push runtime tools (+ optional vmfbs from /work) to device via adb
    ABI="${1:?usage: deploy <abi> [file.vmfb…]}"
    shift
    echo "==> Connecting to $DEVICE"
    adb connect "$DEVICE" || true
    adb -s "$DEVICE" wait-for-device
    for t in iree-run-module iree-benchmark-module; do
      [ -f "/out/$t-$ABI" ] && adb -s "$DEVICE" push "/out/$t-$ABI" "$REMOTE/$t"
    done
    adb -s "$DEVICE" shell "chmod +x $REMOTE/iree-run-module $REMOTE/iree-benchmark-module" || true
    for vmfb in "$@"; do
      [ -f "$vmfb" ] || continue
      echo "==> Pushing $(basename "$vmfb") ($(du -h "$vmfb" | cut -f1))"
      adb -s "$DEVICE" push "$vmfb" "$REMOTE/$(basename "$vmfb")"
    done
    echo "==> Deploy complete"
    ;;

  shell) exec /bin/bash "$@" ;;

  *)
    echo "skainet/iree-android ${IREE_VERSION:-} (NDK ${NDK_VERSION:-}) — IREE Android runtime cross-build env"
    echo ""
    echo "Commands:"
    echo "  build-so <abi> --name <lib> --src /src/<jni>.c [--vulkan] [--api N] [--cmake -D…]"
    echo "                                    JNI .so linking iree_runtime_unified → /out"
    echo "  build-runtime <abi> [--vulkan]    iree-run-module + iree-benchmark-module → /out"
    echo "  export-android-sdk <abi> [--vulkan]  flat headers+static-libs SDK → /out/sdk-<abi>"
    echo "  deploy <abi> [f.vmfb…]            adb push tools + vmfbs to device"
    echo "  shell                             interactive bash"
    echo ""
    echo "Mounts: source at /src (ro), output at /out."
    echo "Cache:  /iree/build-host and /iree/build-<abi> (see repo README; bin/iree-run mounts these)."
    echo "Env:    ANDROID_API (default 29), ADB_DEVICE (default localhost:5555)"
    [ "$cmd" = "help" ] || exit 1
    ;;
esac

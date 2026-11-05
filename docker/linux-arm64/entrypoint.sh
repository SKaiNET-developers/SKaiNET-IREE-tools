#!/usr/bin/env bash
# Subcommand entrypoint for skainet/iree-linux-arm64.
set -euo pipefail

SRC=/iree
BUILD="$SRC/build-linux-arm64"

# Host codegen tools, built once; skipped when a warm /iree/build-host cache is mounted.
# A cache can survive a move between hosts of different architectures (macOS arm64
# laptop ↔ amd64 Linux box): tools of the wrong ELF machine would fail mid-build with
# an exec error, so the cache is validated and rebuilt rather than trusted.
host_tools_ok() {
  local tool="$SRC/build-host/tools/iree-c-embed-data"
  [ -x "$tool" ] || return 1
  case "$(uname -m)" in
    aarch64) file -b "$tool" | grep -q 'aarch64' ;;
    x86_64)  file -b "$tool" | grep -q 'x86-64' ;;
    *) return 0 ;;
  esac
}

ensure_host_tools() {
  if ! host_tools_ok; then
    if [ -d "$SRC/build-host" ] && [ -n "$(ls -A "$SRC/build-host" 2>/dev/null)" ]; then
      echo "==> /iree/build-host cache is missing or built for another architecture; rebuilding"
      find "$SRC/build-host" -mindepth 1 -delete
    fi
    cmake -G Ninja -B "$SRC/build-host" -S "$SRC" -DCMAKE_BUILD_TYPE=Release \
      -DIREE_BUILD_COMPILER=OFF -DIREE_BUILD_TESTS=OFF -DIREE_BUILD_SAMPLES=OFF \
      -DIREE_HAL_DRIVER_DEFAULTS=OFF -DIREE_HAL_DRIVER_LOCAL_TASK=ON -DIREE_HAL_DRIVER_LOCAL_SYNC=ON
    cmake --build "$SRC/build-host" --target iree-flatcc-cli iree-c-embed-data
  fi
}

configure_target() {  # $1 = vulkan ON|OFF
  local VULKAN="$1"
  local CROSS_ARGS=()
  if [ "$(uname -m)" != "aarch64" ]; then
    # amd64 host: cross-compile with the distro GNU aarch64 toolchain.
    CROSS_ARGS=(
      -DCMAKE_SYSTEM_NAME=Linux -DCMAKE_SYSTEM_PROCESSOR=aarch64
      -DCMAKE_C_COMPILER=aarch64-linux-gnu-gcc -DCMAKE_CXX_COMPILER=aarch64-linux-gnu-g++
      -DCMAKE_FIND_ROOT_PATH_MODE_PROGRAM=NEVER
      -DCMAKE_FIND_ROOT_PATH_MODE_LIBRARY=ONLY
      -DCMAKE_FIND_ROOT_PATH_MODE_INCLUDE=ONLY
    )
  fi
  cmake -G Ninja -B "$BUILD" -S "$SRC" \
    "${CROSS_ARGS[@]}" \
    -DIREE_HOST_BIN_DIR="$SRC/build-host/tools" \
    -DCMAKE_BUILD_TYPE=Release \
    -DIREE_BUILD_COMPILER=OFF -DIREE_BUILD_TESTS=OFF -DIREE_BUILD_SAMPLES=OFF \
    -DIREE_HAL_DRIVER_DEFAULTS=OFF -DIREE_HAL_DRIVER_LOCAL_TASK=ON -DIREE_HAL_DRIVER_LOCAL_SYNC=ON \
    -DIREE_HAL_DRIVER_VULKAN="$VULKAN" \
    -DIREE_HAL_EXECUTABLE_LOADER_DEFAULTS=OFF \
    -DIREE_HAL_EXECUTABLE_LOADER_EMBEDDED_ELF=ON \
    -DIREE_HAL_EXECUTABLE_LOADER_SYSTEM_LIBRARY=ON \
    -DIREE_HAL_EXECUTABLE_PLUGIN_DEFAULTS=OFF \
    -DIREE_ENABLE_THREADING=ON -DIREE_ENABLE_WERROR=OFF
}

strip_tool() {
  command -v aarch64-linux-gnu-strip || command -v llvm-strip || command -v strip
}

# Upstream license set for everything the runtime build can link: the IREE LICENSE
# (Apache-2.0 WITH LLVM-exception) plus the license of every initialized runtime
# submodule. The Python wheel equivalent ships no license texts at all, so consumers
# staging these binaries take their notice texts from here.
collect_licenses() {
  local DEST="$1"
  rm -rf "$DEST"; mkdir -p "$DEST"
  cp "$SRC/LICENSE" "$DEST/LICENSE.iree"
  git -C "$SRC" submodule status | awk '{print $2}' | while read -r module; do
    [ -d "$SRC/$module" ] || continue
    for name in LICENSE LICENSE.txt LICENSE.md LICENSE.TXT COPYING; do
      if [ -f "$SRC/$module/$name" ]; then
        cp "$SRC/$module/$name" "$DEST/LICENSE.$(basename "$module")"
        break
      fi
    done
  done
  echo "==> $DEST: $(find "$DEST" -type f | wc -l) license files"
}

build_report() {  # $1 = vulkan ON|OFF, rest = built file paths
  local VULKAN="$1"; shift
  python3 - "$VULKAN" "$@" <<'PY'
import hashlib, json, os, subprocess, sys
vulkan = sys.argv[1] == "ON"
files = []
for path in sys.argv[2:]:
    digest = hashlib.sha256()
    with open(path, "rb") as stream:
        for chunk in iter(lambda: stream.read(1 << 20), b""):
            digest.update(chunk)
    files.append({"file": os.path.basename(path), "sha256": digest.hexdigest(),
                  "size_bytes": os.path.getsize(path)})
commit = subprocess.run(["git", "-C", "/iree", "rev-parse", "HEAD"],
                        capture_output=True, text=True, check=True).stdout.strip()
report = {"schema_version": 1, "builder_image": "skainet/iree-linux-arm64",
          "iree_version": os.environ["IREE_VERSION"], "iree_git_commit": commit,
          "target_triple": "aarch64-linux-gnu", "vulkan": vulkan,
          "hal_drivers": ["local-task", "local-sync"] + (["vulkan"] if vulkan else []),
          "license": "Apache-2.0 WITH LLVM-exception", "license_files": "licenses/",
          "files": files}
with open("/out/iree-runtime-build.json", "w") as stream:
    json.dump(report, stream, indent=2)
    stream.write("\n")
print("==> /out/iree-runtime-build.json")
PY
}

cmd="${1:-help}"
[ $# -gt 0 ] && shift

case "$cmd" in

  build-runtime)
    # build-runtime [--vulkan] — iree-run-module + iree-benchmark-module + licenses
    # + build report → /out. Binaries are aarch64 glibc ELF, suffixed -linux-arm64.
    VULKAN="OFF"
    [ "${1:-}" = "--vulkan" ] && VULKAN="ON"
    mkdir -p /out
    ensure_host_tools
    configure_target "$VULKAN"
    cmake --build "$BUILD" --target iree-run-module iree-benchmark-module
    STRIP="$(strip_tool)"
    BUILT=()
    for t in iree-run-module iree-benchmark-module; do
      BIN=$(find "$BUILD" -name "$t" -type f | head -1)
      [ -n "$BIN" ] || { echo "WARN: $t not built"; continue; }
      cp "$BIN" "/out/$t-linux-arm64"
      "$STRIP" "/out/$t-linux-arm64" || true
      BUILT+=("/out/$t-linux-arm64")
      echo "built: /out/$t-linux-arm64  ($(file "/out/$t-linux-arm64" 2>/dev/null | cut -d: -f2-))"
    done
    collect_licenses /out/licenses
    build_report "$VULKAN" "${BUILT[@]}"
    ;;

  export-sdk)
    # export-sdk [--vulkan] — flat headers + static libs SDK → /out/sdk-linux-arm64/
    # (counterpart of the android image's export-android-sdk; consumers link runtime
    # hosts, JNI bridges or C-ABI workers against these from their own CMake)
    VULKAN="OFF"
    [ "${1:-}" = "--vulkan" ] && VULKAN="ON"
    DEST="/out/sdk-linux-arm64"
    ensure_host_tools
    configure_target "$VULKAN"
    cmake --build "$BUILD" --target iree_runtime_unified
    rm -rf "$DEST"; mkdir -p "$DEST/include" "$DEST/lib"
    find "$BUILD" -name '*.a' -exec cp {} "$DEST/lib/" \;
    (cd "$SRC/runtime/src" && find iree -name '*.h' -exec cp --parents {} "$DEST/include/" \;)
    (cd "$BUILD/runtime/src" && find iree -name '*.h' -exec cp --parents {} "$DEST/include/" \; 2>/dev/null || true)
    collect_licenses "$DEST/licenses"
    echo "==> $DEST: $(find "$DEST/lib" -name '*.a' | wc -l) archives, headers under include/iree"
    ;;

  shell) exec /bin/bash "$@" ;;

  *)
    echo "skainet/iree-linux-arm64 ${IREE_VERSION:-} — IREE Linux AArch64 runtime (cross-)build env"
    echo ""
    echo "Commands:"
    echo "  build-runtime [--vulkan]   iree-run-module + iree-benchmark-module (aarch64 glibc)"
    echo "                             + licenses/ + iree-runtime-build.json → /out"
    echo "  export-sdk [--vulkan]      flat headers+static-libs SDK → /out/sdk-linux-arm64"
    echo "  shell                      interactive bash"
    echo ""
    echo "Mounts: source at /src (ro), output at /out."
    echo "Cache:  /iree/build-host and /iree/build-linux-arm64 (bin/iree-run mounts these)."
    [ "$cmd" = "help" ] || exit 1
    ;;
esac

#!/usr/bin/env bash
# Gate 1 (binary reproduction): rebuild libskainet_embedder.so with skainet/iree-android
# and compare against the committed jniLibs in skainet-embedder-android.
# Same NDK (r27c) and CMake flags → expect identical dynamic symbols/NEEDED and ~same size
# (we add -Wl,-z,max-page-size=16384, so segment alignment may legitimately differ).
#
#   ./verify-embedder-so.sh [embedder-repo] [abi…]
set -euo pipefail
HERE="$(cd "$(dirname "$0")/.." && pwd)"
# shellcheck source=/dev/null
source "$HERE/versions.env"
IMAGE="skainet/iree-android:$IREE_VERSION"
REPO="${1:?usage: verify-embedder-so.sh <path-to-skainet-embedder-android-checkout>}"
shift || true
ABIS=("${@:-arm64-v8a armeabi-v7a}")
[ $# -gt 0 ] && ABIS=("$@") || ABIS=(arm64-v8a armeabi-v7a)

CACHE="${IREE_CACHE:-$HOME/.cache/skainet-iree/$IREE_VERSION}"
FAIL=0

for ABI in "${ABIS[@]}"; do
  echo "=== $ABI ==="
  REF="$REPO/embedder/src/main/jniLibs/$ABI/libskainet_embedder.so"
  [ -f "$REF" ] || { echo "SKIP: no committed reference at $REF"; continue; }
  OUT="$(mktemp -d)"
  mkdir -p "$CACHE/build-host" "$CACHE/build-$ABI"
  docker run --rm \
    -v "$REPO/native":/src:ro -v "$OUT":/out \
    -v "$CACHE/build-host":/iree/build-host \
    -v "$CACHE/build-$ABI":/iree/build-$ABI \
    "$IMAGE" build-so "$ABI" --name skainet_embedder --src /src/skainet_embedder_jni.c --vulkan
  NEW="$OUT/libskainet_embedder.so"

  # 1. ELF header + dynamic section: machine, NEEDED, soname must match.
  for f in "$REF" "$NEW"; do
    readelf -h "$f" | grep -E 'Class|Machine|Flags' > "$f.hdr" || true
    readelf -d "$f" | grep -E 'NEEDED|SONAME' | sed 's/^[[:space:]]*//' | sort > "$f.dyn" || true
  done
  diff "$REF.hdr" "$NEW.hdr" && echo "OK: ELF header matches" || { echo "FAIL: ELF header differs"; FAIL=1; }
  diff "$REF.dyn" "$NEW.dyn" && echo "OK: NEEDED/SONAME match" || { echo "FAIL: dynamic deps differ"; FAIL=1; }

  # 2. Exported dynamic symbols must be identical sets.
  for f in "$REF" "$NEW"; do
    nm -D --defined-only "$f" 2>/dev/null | awk '{print $NF}' | sort > "$f.sym"
  done
  if diff -q "$REF.sym" "$NEW.sym" >/dev/null; then
    echo "OK: exported symbol sets identical ($(wc -l < "$NEW.sym") symbols)"
  else
    echo "FAIL: exported symbols differ:"; diff "$REF.sym" "$NEW.sym" | head -20; FAIL=1
  fi

  # 3. Size within ±5%.
  R=$(stat -c%s "$REF"); N=$(stat -c%s "$NEW")
  PCT=$(( (N - R) * 100 / R )); PCT=${PCT#-}
  if [ "$PCT" -le 5 ]; then
    echo "OK: size $N vs $R (${PCT}% delta)"
  else
    echo "FAIL: size delta ${PCT}% ($N vs $R)"; FAIL=1
  fi
  rm -f "$REF".{hdr,dyn,sym}
done

[ "$FAIL" -eq 0 ] && echo "PASS: binary reproduction verified" || { echo "FAILED — see above"; exit 1; }

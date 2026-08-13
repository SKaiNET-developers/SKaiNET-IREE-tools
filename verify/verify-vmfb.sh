#!/usr/bin/env bash
# Gate 2 (compiler reproduction, self-contained): compile a tiny StableHLO module with the
# new compiler image, run it host-side, and check the numeric result.
set -euo pipefail
HERE="$(cd "$(dirname "$0")/.." && pwd)"
# shellcheck source=/dev/null
source "$HERE/versions.env"
IMAGE="${IREE_IMAGE:-skainet/iree-compiler:$IREE_VERSION}"

WORK="$(mktemp -d)"
trap 'rm -rf "$WORK"' EXIT
cat > "$WORK/add.mlir" <<'MLIR'
module {
  func.func @add(%a: tensor<4xf32>, %b: tensor<4xf32>) -> tensor<4xf32> {
    %0 = stablehlo.add %a, %b : tensor<4xf32>
    return %0 : tensor<4xf32>
  }
}
MLIR

docker run --rm -v "$WORK":/work -w /work "$IMAGE" \
  compile -- --iree-input-type=stablehlo --iree-hal-target-backends=llvm-cpu add.mlir -o add.vmfb

OUT=$(docker run --rm -v "$WORK":/work -w /work "$IMAGE" \
  run-module --module=add.vmfb --function=add \
  --input=4xf32=1,2,3,4 --input=4xf32=10,20,30,40 --device=local-task)

echo "$OUT"
echo "$OUT" | grep -q "11 22 33 44" || { echo "FAIL: unexpected result"; exit 1; }

VER=$(docker run --rm --entrypoint sh "$IMAGE" -c 'echo $IREE_VERSION')
[ "$VER" = "$IREE_VERSION" ] || { echo "FAIL: image reports IREE_VERSION=$VER, expected $IREE_VERSION"; exit 1; }
echo "PASS: $IMAGE compiles + runs, pin $VER"

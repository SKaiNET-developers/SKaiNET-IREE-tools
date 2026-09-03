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

# Gate 2b (SPIR-V codegen reproduction): a fused gather + reduce + select dispatch is the shape that
# IREE 3.11.0 could not lower for vulkan-spirv ("failed to legalize operation 'vector.step'",
# iree-org/iree#24035, fixed by #24046 after 3.11.0). Compile-only: no GPU on the host.
cat > "$WORK/gather.mlir" <<'MLIR'
module {
  func.func @gather(%table: tensor<64x8xf32>, %ids: tensor<1x4xi32>) -> tensor<1x4xf32> {
    %g = "stablehlo.gather"(%table, %ids) <{dimension_numbers = #stablehlo.gather<offset_dims = [2], collapsed_slice_dims = [0], start_index_map = [0], index_vector_dim = 2>, slice_sizes = array<i64: 1, 8>, indices_are_sorted = false}> : (tensor<64x8xf32>, tensor<1x4xi32>) -> tensor<1x4x8xf32>
    %z = stablehlo.constant dense<0.0> : tensor<f32>
    %s = stablehlo.reduce(%g init: %z) applies stablehlo.add across dimensions = [2] : (tensor<1x4x8xf32>, tensor<f32>) -> tensor<1x4xf32>
    %c = stablehlo.constant dense<0> : tensor<1x4xi32>
    %m = stablehlo.compare GT, %ids, %c : (tensor<1x4xi32>, tensor<1x4xi32>) -> tensor<1x4xi1>
    %zz = stablehlo.constant dense<0.0> : tensor<1x4xf32>
    %r = stablehlo.select %m, %s, %zz : tensor<1x4xi1>, tensor<1x4xf32>
    return %r : tensor<1x4xf32>
  }
}
MLIR
if docker run --rm -v "$WORK":/work -w /work "$IMAGE" \
  compile -- --iree-input-type=stablehlo --iree-hal-target-backends=vulkan-spirv --iree-vulkan-target=valhall4 gather.mlir -o gather.vmfb >/dev/null 2>&1; then
  echo "PASS: vulkan-spirv gather+select dispatch compiles (iree#24035 fixed in this pin)"
else
  echo "WARN: vulkan-spirv gather+select dispatch does not compile with this pin (iree#24035, expected on <= 3.11.0)"
fi

VER=$(docker run --rm --entrypoint sh "$IMAGE" -c 'echo $IREE_VERSION')
[ "$VER" = "$IREE_VERSION" ] || { echo "FAIL: image reports IREE_VERSION=$VER, expected $IREE_VERSION"; exit 1; }
echo "PASS: $IMAGE compiles + runs, pin $VER"

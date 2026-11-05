"""I2_S (ternary/BitNet) repack and scale resolution.

Reimplements, byte-for-byte, the logic in SKaiNET core's
``skainet-io/skainet-io-gguf/src/commonMain/kotlin/sk/ainet/io/gguf/I2sRepack.kt``
and ``I2sScale.kt`` -- kept here so this repo's conversion tool has no
dependency on the SKaiNET JVM toolchain. See ``convert/README.md`` for the
tradeoff (real duplication of tested format logic) and why it was chosen
anyway.

Layouts, from BitNet.cpp's ``quantize_i2_s`` (src/ggml-bitnet-mad.cpp) and
NeoGPU's ``convert_bitnet_to_gguf.py`` -- a property of the *converter*
that wrote the file, not recoverable from its bytes:

- ``group_128`` / ``group_64``: BitNet.cpp packs a ``qk``-element block
  (128 on x86/AVX, 64 on ARM/NEON) so element ``j`` of the block lands at
  byte ``j % (qk/4)``, bit-pair ``6 - 2*(j // (qk/4))`` (high bit-pair
  first).
- ``sequential``: NeoGPU packs four consecutive elements per byte, low
  bit-pair first -- already the target order below.

Every layout maps code ``{0,1,2} -> {-1,0,+1}``; code ``3`` has no ternary
meaning and is rejected at import, matching core's fail-fast (a file
containing it is corrupt, not silently wrong).
"""

from __future__ import annotations

import struct
from typing import Optional

from gguf_reader import GGML_TYPE_F32, GGML_TYPE_I2_S, GgufFile, TensorInfo

GROUP_128 = "group_128"
GROUP_64 = "group_64"
SEQUENTIAL = "sequential"
_BLOCK_ELEMENTS = {GROUP_128: 128, GROUP_64: 64, SEQUENTIAL: 4}


def _require_valid_code(code: int, element: int) -> None:
    if code == 3:
        raise ValueError(
            f"I2_S element {element} decodes to byte code 3, which has no ternary "
            "meaning -- the file is corrupt"
        )


def to_sequential_payload(payload: bytes, element_count: int, layout: str) -> bytes:
    """[payload]'s codes, repacked into the sequential BITNET_B1_58 payload
    order (four codes per byte, low bit-pair first) -- the mirror of
    ``I2sRepack.toSequentialPayload``.
    """
    if element_count % 4 != 0:
        raise ValueError(f"I2_S element count must be a multiple of 4; got {element_count}")
    payload_bytes = element_count // 4
    if len(payload) < payload_bytes:
        raise ValueError(f"I2_S payload needs {payload_bytes} bytes for {element_count} elements; got {len(payload)}")

    if layout == SEQUENTIAL:
        for i in range(payload_bytes):
            b = payload[i]
            for lane in range(4):
                element = i * 4 + lane
                if element >= element_count:
                    break
                _require_valid_code((b >> (lane * 2)) & 3, element)
        return payload[:payload_bytes]

    qk = _BLOCK_ELEMENTS[layout]
    if element_count % qk != 0:
        other = GROUP_64 if layout == GROUP_128 else GROUP_128
        raise ValueError(
            f"a {layout} I2_S tensor must be a multiple of {qk} elements; got {element_count} "
            f"(the file may be the other BitNet.cpp flavor -- try {other})"
        )
    bytes_per_block = qk // 4
    out = bytearray(payload_bytes)
    for element in range(element_count):
        jb = element % qk
        src = payload[(element // qk) * bytes_per_block + jb % bytes_per_block]
        code = (src >> (6 - 2 * (jb // bytes_per_block))) & 3
        _require_valid_code(code, element)
        shift = (element % 4) * 2
        out[element // 4] |= code << shift
    return bytes(out)


def with_scale(payload: bytes, scale: float) -> bytes:
    """[payload] with [scale] appended as a little-endian FP32 trailer --
    the complete BITNET_B1_58 buffer. Mirror of ``I2sRepack.withScale``.
    """
    return payload + struct.pack("<f", scale)


def _le_f32(data: bytes, offset: int = 0) -> float:
    return struct.unpack_from("<f", data, offset)[0]


def _companion_scale_tensor(gguf: GgufFile, tensor: TensorInfo) -> Optional[TensorInfo]:
    companion = gguf.tensor(f"{tensor.name}_scale")
    if companion is not None and companion.ggml_type == GGML_TYPE_F32:
        return companion
    return None


def _trailer_scale(gguf: GgufFile, tensor: TensorInfo) -> Optional[float]:
    try:
        value = _le_f32(gguf.read_at(tensor.absolute_data_offset + tensor.n_bytes, 4))
    except (IOError, struct.error):
        return None
    if value != value or value in (float("inf"), float("-inf")) or value == 0.0:  # NaN/inf/zero
        return None
    return value


def _companion_inverse(gguf: GgufFile, tensor: TensorInfo) -> Optional[float]:
    companion = _companion_scale_tensor(gguf, tensor)
    if companion is None:
        return None
    try:
        value = _le_f32(gguf.read_at(companion.absolute_data_offset, 4))
    except (IOError, struct.error):
        return None
    if value != value or value in (float("inf"), float("-inf")) or value == 0.0:
        return None
    return 1.0 / value


def resolve_scale(gguf: GgufFile, tensor: TensorInfo, layout: str) -> float:
    """The per-tensor FP32 scale of an I2_S weight, from wherever its
    converter put it -- mirror of ``resolveI2sScale`` in ``I2sScale.kt``.
    See that file for the full rationale; the resolution order must match
    exactly, or a converted archive could carry a different scale than
    SKaiNET core would have computed for the same source file.
    """
    if layout in (GROUP_128, GROUP_64):
        trailer = _trailer_scale(gguf, tensor)
        if trailer is not None:
            return trailer
        inverse = _companion_inverse(gguf, tensor)
        return inverse if inverse is not None else 1.0
    if layout == SEQUENTIAL:
        inverse = _companion_inverse(gguf, tensor)
        if inverse is not None:
            return inverse
        trailer = _trailer_scale(gguf, tensor)
        return trailer if trailer is not None else 1.0
    raise ValueError(f"unknown I2_S layout: {layout}")


def trailer_scale_is_mappable(gguf: GgufFile, tensor: TensorInfo, layout: str) -> bool:
    """Mirror of ``i2sTrailerScaleIsMappable`` -- true only when converting
    this tensor's raw bytes to SEQUENTIAL+trailer would be redundant
    because they already are one. Exposed so callers can skip a no-op
    conversion; this tool still always re-validates and re-copies rather
    than special-casing it, since a standalone CLI run is not a hot path.
    """
    return layout == SEQUENTIAL and _companion_scale_tensor(gguf, tensor) is None and _trailer_scale(gguf, tensor) is not None

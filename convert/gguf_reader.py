"""Minimal read-only GGUF v3 parser.

Reimplements exactly the subset of GGUF's binary format that
``sk.ainet.io.gguf.StreamingGGUFReader`` (SKaiNET core,
``skainet-io/skainet-io-gguf/src/commonMain/kotlin/sk/ainet/io/gguf/StreamingGGUFReader.kt``)
uses: the header, the key-value section (parsed only far enough to skip each
entry correctly -- key/value *contents* are not needed by this tool, only
the byte offsets that follow), and the tensor-info section (name, dims,
GGML type, and the resulting absolute data offset).

Kept intentionally standalone (stdlib only, no pip dependencies) so this
tool runs without the SKaiNET JVM toolchain -- see ``convert/README.md``
for why this conversion lives here rather than in SKaiNET core.
"""

from __future__ import annotations

import struct
from dataclasses import dataclass
from typing import BinaryIO, List, Optional

GGUF_MAGIC = 0x46554747
GGUF_DEFAULT_ALIGNMENT = 32
SUPPORTED_VERSIONS = (2, 3)

# GGUFValueType -- must match sk.ainet.io.gguf.GGUFValueType exactly; only
# used here to skip KV values of a type we don't otherwise care about.
_UINT8, _INT8, _UINT16, _INT16, _UINT32, _INT32, _FLOAT32, _BOOL, _STRING, _ARRAY, _UINT64, _INT64, _FLOAT64 = range(13)

# GGMLQuantizationType values relevant to this tool -- must match
# sk.ainet.io.gguf.GGMLQuantizationType. Any other type is passed through
# opaquely by name/value; this tool never needs to interpret their bytes.
GGML_TYPE_I2_S = 36
GGML_TYPE_F32 = 0


@dataclass
class TensorInfo:
    name: str
    dims: List[int]  # GGUF `ne` order, fastest-varying first
    ggml_type: int
    n_elements: int
    n_bytes: int  # payload size implied by the type's own block math (no trailer)
    absolute_data_offset: int


class GgufFile:
    """A read-only, seekable view over one GGUF file's tensor layout."""

    def __init__(self, handle: BinaryIO, tensors: List[TensorInfo]):
        self._handle = handle
        self.tensors = tensors

    @staticmethod
    def open(path: str) -> "GgufFile":
        handle = open(path, "rb")
        try:
            tensors = _parse(handle)
            return GgufFile(handle, tensors)
        except Exception:
            handle.close()
            raise

    def close(self) -> None:
        self._handle.close()

    def __enter__(self) -> "GgufFile":
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    def read_at(self, offset: int, length: int) -> bytes:
        self._handle.seek(offset)
        data = self._handle.read(length)
        if len(data) != length:
            raise IOError(f"short read at offset {offset}: wanted {length} bytes, got {len(data)}")
        return data

    def tensor(self, name: str) -> Optional[TensorInfo]:
        return next((t for t in self.tensors if t.name == name), None)


def _read_u32(h: BinaryIO) -> int:
    return struct.unpack("<I", h.read(4))[0]


def _read_u64(h: BinaryIO) -> int:
    return struct.unpack("<Q", h.read(8))[0]


def _read_string(h: BinaryIO) -> str:
    length = _read_u64(h)
    return h.read(length).decode("utf-8")


def _skip_value(h: BinaryIO, value_type: int) -> None:
    """Advance past one KV value of `value_type` without decoding it."""
    if value_type in (_UINT8, _INT8, _BOOL):
        h.read(1)
    elif value_type in (_UINT16, _INT16):
        h.read(2)
    elif value_type in (_UINT32, _INT32, _FLOAT32):
        h.read(4)
    elif value_type in (_UINT64, _INT64, _FLOAT64):
        h.read(8)
    elif value_type == _STRING:
        _read_string(h)
    elif value_type == _ARRAY:
        elem_type = _read_u32(h)
        count = _read_u64(h)
        for _ in range(count):
            _skip_value(h, elem_type)
    else:
        raise ValueError(f"unknown GGUFValueType: {value_type}")


def _parse(h: BinaryIO) -> List[TensorInfo]:
    magic = _read_u32(h)
    if magic != GGUF_MAGIC:
        raise ValueError(f"not a GGUF file: magic 0x{magic:08x} != 0x{GGUF_MAGIC:08x}")
    version = _read_u32(h)
    if version not in SUPPORTED_VERSIONS:
        raise ValueError(f"unsupported GGUF version {version} (supported: {SUPPORTED_VERSIONS})")
    tensor_count = _read_u64(h)
    kv_count = _read_u64(h)

    alignment = GGUF_DEFAULT_ALIGNMENT
    for _ in range(kv_count):
        key = _read_string(h)
        value_type = _read_u32(h)
        if key == "general.alignment" and value_type in (_UINT32, _INT32):
            alignment = _read_u32(h)
        else:
            _skip_value(h, value_type)

    parsed = []
    for _ in range(tensor_count):
        name = _read_string(h)
        n_dims = _read_u32(h)
        dims = [_read_u64(h) for _ in range(n_dims)]
        ggml_type = _read_u32(h)
        relative_offset = _read_u64(h)
        parsed.append((name, dims, ggml_type, relative_offset))

    end_of_tensor_info = h.tell()
    padding = end_of_tensor_info % alignment
    data_offset = end_of_tensor_info + (alignment - padding if padding else 0)

    tensors = []
    for name, dims, ggml_type, relative_offset in parsed:
        n_elements = 1
        for d in dims:
            n_elements *= d
        if not dims:
            n_elements = 0
        n_bytes = _payload_bytes(ggml_type, n_elements)
        tensors.append(
            TensorInfo(
                name=name,
                dims=dims,
                ggml_type=ggml_type,
                n_elements=n_elements,
                n_bytes=n_bytes,
                absolute_data_offset=data_offset + relative_offset,
            )
        )
    return tensors


def _payload_bytes(ggml_type: int, n_elements: int) -> int:
    """Payload byte size for the GGML types this tool actually reads (I2_S,
    and F32 for a companion scale scalar). This converter only ever
    extracts I2_S tensors -- every other tensor in the file (Q4_K, F16
    embeddings, the rest of a real model) is left untouched and its bytes
    are never read, so its size is reported as 0 rather than computed:
    getting a real model's non-I2_S block math right is not this tool's
    job.
    """
    if ggml_type == GGML_TYPE_I2_S:
        if n_elements % 4 != 0:
            raise ValueError(f"I2_S element count must be a multiple of 4; got {n_elements}")
        return n_elements // 4
    if ggml_type == GGML_TYPE_F32:
        return n_elements * 4
    return 0

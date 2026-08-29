"""IREE parameter archive (`.irpa`) writer, v0 binary format.

Byte-for-byte reimplementation of SKaiNET core's
``skainet-io/skainet-io-iree-params/src/commonMain/kotlin/sk/ainet/io/irpa/IrpaWriter.kt``,
which documents the format against IREE's own ``parameter_archive.h``:

    +-------------------------- 40 B --------------------------+
    | header_v0 (magic="IRPA", segments)                        |
    +-------------------------- pad to 16 ----------------------+
    | entry_segment (DATA entries, each 80 B aligned to 16)     |
    +-------------------------- no padding ---------------------+
    | metadata_segment (concatenated key bytes, per entry)      |
    +-------------------------- pad to entry.minimum_alignment -+
    | storage_segment (tensor bytes, each block aligned to 64)  |
    +-----------------------------------------------------------+

All u16/u32/u64 values little-endian. Offsets inside the header are
relative to the header start; inside entries, to the owning segment's
offset. `iree-compile --iree-opt-import-parameters=<path>.irpa` inlines
the referenced bytes at compile time; `iree-run-module
--parameters=<scope>=<path>.irpa` loads them at runtime. See core's
``IrpaWriter.kt`` for the full rationale (issue #523 there).
"""

from __future__ import annotations

import struct
from dataclasses import dataclass
from typing import BinaryIO, List

MAGIC = 0x41505249  # "IRPA" little-endian
HEADER_FIXED_SIZE = 40
SEGMENT_REFS_SIZE = 48
HEADER_BLOCK_SIZE = HEADER_FIXED_SIZE + SEGMENT_REFS_SIZE  # 88
HEADER_ALIGNMENT = 16
ENTRY_HEADER_SIZE_DATA = 80
ENTRY_SIZE_ALIGNED = ENTRY_HEADER_SIZE_DATA  # already 16-aligned
ENTRY_TYPE_DATA = 2
DEFAULT_DATA_ALIGNMENT = 64


def _align_up(value: int, alignment: int) -> int:
    return (value + alignment - 1) & ~(alignment - 1)


@dataclass
class IrpaEntry:
    """One named byte buffer to place in the archive."""

    key: str
    data: bytes


def write(entries: List[IrpaEntry], sink: BinaryIO) -> None:
    """Write an `.irpa` archive containing every entry to `sink`. Mirror of
    ``IrpaWriter.write``.
    """
    if not entries:
        raise ValueError("write() requires at least one entry; empty archives are not useful.")

    entry_segment_offset = _align_up(HEADER_BLOCK_SIZE, HEADER_ALIGNMENT)
    entry_segment_length = len(entries) * ENTRY_SIZE_ALIGNED
    metadata_segment_offset = entry_segment_offset + entry_segment_length
    key_bytes_list = [e.key.encode("utf-8") for e in entries]
    metadata_segment_length = sum(len(k) for k in key_bytes_list)

    storage_segment_offset = _align_up(metadata_segment_offset + metadata_segment_length, DEFAULT_DATA_ALIGNMENT)

    storage_cursor = 0
    per_entry_storage_offset = []
    for e in entries:
        aligned = _align_up(storage_cursor, DEFAULT_DATA_ALIGNMENT)
        per_entry_storage_offset.append(aligned)
        storage_cursor = aligned + len(e.data)
    storage_segment_length = storage_cursor

    _write_header(
        sink,
        entry_count=len(entries),
        entry_segment_offset=entry_segment_offset,
        entry_segment_length=entry_segment_length,
        metadata_segment_offset=metadata_segment_offset,
        metadata_segment_length=metadata_segment_length,
        storage_segment_offset=storage_segment_offset,
        storage_segment_length=storage_segment_length,
    )
    sink.write(b"\x00" * (entry_segment_offset - HEADER_BLOCK_SIZE))

    metadata_cursor = 0
    for idx, (key_bytes, entry) in enumerate(zip(key_bytes_list, entries)):
        _write_data_entry(
            sink,
            name_offset=metadata_cursor,
            name_length=len(key_bytes),
            storage_offset=per_entry_storage_offset[idx],
            storage_length=len(entry.data),
        )
        metadata_cursor += len(key_bytes)

    for key_bytes in key_bytes_list:
        sink.write(key_bytes)

    metadata_end_abs = metadata_segment_offset + metadata_segment_length
    sink.write(b"\x00" * (storage_segment_offset - metadata_end_abs))

    written_in_storage = 0
    for i, entry in enumerate(entries):
        entry_offset = per_entry_storage_offset[i]
        sink.write(b"\x00" * (entry_offset - written_in_storage))
        sink.write(entry.data)
        written_in_storage = entry_offset + len(entry.data)
    # No trailing file-level pad -- optional per the spec; mmap readers
    # tolerate a short tail.


def _write_header(
    sink: BinaryIO,
    entry_count: int,
    entry_segment_offset: int,
    entry_segment_length: int,
    metadata_segment_offset: int,
    metadata_segment_length: int,
    storage_segment_offset: int,
    storage_segment_length: int,
) -> None:
    sink.write(struct.pack("<I", MAGIC))  # 0: magic
    sink.write(struct.pack("<H", 0))  # 4: version_major
    sink.write(struct.pack("<H", 0))  # 6: version_minor
    sink.write(struct.pack("<Q", HEADER_FIXED_SIZE))  # 8: header_size
    sink.write(struct.pack("<Q", 0))  # 16: next_header_offset
    sink.write(struct.pack("<Q", 0))  # 24: flags
    sink.write(struct.pack("<Q", entry_count))  # 32: entry_count
    sink.write(struct.pack("<Q", entry_segment_offset))  # 40: entry.offset
    sink.write(struct.pack("<Q", entry_segment_length))  # 48: entry.length
    sink.write(struct.pack("<Q", metadata_segment_offset))  # 56: metadata.offset
    sink.write(struct.pack("<Q", metadata_segment_length))  # 64: metadata.length
    sink.write(struct.pack("<Q", storage_segment_offset))  # 72: storage.offset
    sink.write(struct.pack("<Q", storage_segment_length))  # 80: storage.length
    # Total written: 88 bytes (HEADER_BLOCK_SIZE).


def _write_data_entry(
    sink: BinaryIO,
    name_offset: int,
    name_length: int,
    storage_offset: int,
    storage_length: int,
) -> None:
    sink.write(struct.pack("<Q", ENTRY_HEADER_SIZE_DATA))  # entry_size
    sink.write(struct.pack("<I", ENTRY_TYPE_DATA))  # type
    sink.write(struct.pack("<I", 0))  # 4-byte pad so `flags` (u64) lands 8-aligned
    sink.write(struct.pack("<Q", 0))  # flags
    sink.write(struct.pack("<Q", name_offset))
    sink.write(struct.pack("<Q", name_length))
    sink.write(struct.pack("<Q", 0))  # metadata.offset
    sink.write(struct.pack("<Q", 0))  # metadata.length
    sink.write(struct.pack("<Q", DEFAULT_DATA_ALIGNMENT))  # minimum_alignment
    sink.write(struct.pack("<Q", storage_offset))
    sink.write(struct.pack("<Q", storage_length))
    # Total: 80 bytes (ENTRY_HEADER_SIZE_DATA), already 16-aligned.

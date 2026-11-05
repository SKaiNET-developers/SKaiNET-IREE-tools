"""Tests for the GGUF -> .irpa conversion tool.

Run with: `cd convert && python3 -m unittest test_gguf_to_irpa -v`
(stdlib unittest only -- no pytest/pip dependency, matching this repo's
Docker-only, no-registry minimal-dependency approach elsewhere).
"""

from __future__ import annotations

import io
import os
import random
import struct
import tempfile
import unittest

import gguf_to_irpa
import i2s
import irpa_writer
from gguf_reader import GgufFile

GGUF_MAGIC = 0x46554747


def _write_gguf_string(buf: io.BytesIO, s: str) -> None:
    b = s.encode("utf-8")
    buf.write(struct.pack("<Q", len(b)))
    buf.write(b)


def build_synthetic_gguf(tensors: list[tuple[str, int, bytes, int]], extra_f32: dict[str, float] | None = None) -> bytes:
    """A minimal, from-scratch GGUF v3 writer -- test-fixture-only, mirroring
    SKaiNET core's `SyntheticGguf.write` test helper closely enough to
    build the same shapes, but independent of it (this repo has no
    dependency on SKaiNET core).

    `tensors`: list of (name, ggml_type, data, n_elements).
    `extra_f32`: extra rank-1, 1-element F32 tensors (e.g. a companion
    `<name>_scale`), by name -> value.
    """
    extra_f32 = extra_f32 or {}
    alignment = 32

    info = io.BytesIO()
    all_tensors = list(tensors) + [(name, 0, struct.pack("<f", value), 1) for name, value in extra_f32.items()]
    offsets = []
    cursor = 0
    for name, ggml_type, data, n_elements in all_tensors:
        _write_gguf_string(info, name)
        info.write(struct.pack("<I", 1))  # n_dims
        info.write(struct.pack("<Q", n_elements))  # dims[0]
        info.write(struct.pack("<I", ggml_type))
        info.write(struct.pack("<Q", cursor))
        offsets.append(cursor)
        cursor += len(data)
        pad = (-len(data)) % alignment
        cursor += pad

    header = io.BytesIO()
    header.write(struct.pack("<I", GGUF_MAGIC))
    header.write(struct.pack("<I", 3))  # version
    header.write(struct.pack("<Q", len(all_tensors)))  # tensor_count
    header.write(struct.pack("<Q", 0))  # kv_count

    body = header.getvalue() + info.getvalue()
    pad = (-len(body)) % alignment
    body += b"\x00" * pad

    for (name, ggml_type, data, n_elements), off in zip(all_tensors, offsets):
        assert len(body) == len(header.getvalue()) + len(info.getvalue()) + pad + off
        body += data
        tail_pad = (-len(data)) % alignment
        body += b"\x00" * tail_pad

    return body


def pack_group(codes: list[int], qk: int) -> bytes:
    bytes_per_block = qk // 4
    out = bytearray(len(codes) // 4)
    for j, code in enumerate(codes):
        jb = j % qk
        byte_index = (j // qk) * bytes_per_block + jb % bytes_per_block
        out[byte_index] |= code << (6 - 2 * (jb // bytes_per_block))
    return bytes(out)


def pack_sequential(codes: list[int]) -> bytes:
    out = bytearray(len(codes) // 4)
    for j, code in enumerate(codes):
        out[j // 4] |= code << ((j % 4) * 2)
    return bytes(out)


def reference_decode(codes: list[int], scale: float) -> list[float]:
    return [(c - 1) * scale for c in codes]


GGML_TYPE_I2_S = 36


class GgufToIrpaTest(unittest.TestCase):
    def _write_temp_gguf(self, data: bytes) -> str:
        fd, path = tempfile.mkstemp(suffix=".gguf")
        os.close(fd)
        self.addCleanup(os.remove, path)
        with open(path, "wb") as f:
            f.write(data)
        return path

    def test_group128_with_trailer_scale(self):
        rng = random.Random(1)
        codes = [rng.randrange(3) for _ in range(256)]  # never 3
        payload = pack_group(codes, qk=128)
        scale = 0.5
        gguf_bytes = build_synthetic_gguf([("attn.w", GGML_TYPE_I2_S, payload + struct.pack("<f", scale), 256)])

        path = self._write_temp_gguf(gguf_bytes)
        entries = gguf_to_irpa.convert(path, layout="group_128")

        self.assertEqual(1, len(entries))
        self.assertEqual("attn.w", entries[0].key)
        decoded_payload = entries[0].data[:-4]
        decoded_scale = struct.unpack("<f", entries[0].data[-4:])[0]
        self.assertAlmostEqual(scale, decoded_scale, places=6)

        got_codes = []
        for byte in decoded_payload:
            for lane in range(4):
                got_codes.append((byte >> (lane * 2)) & 3)
        self.assertEqual(codes, got_codes[: len(codes)])

    def test_sequential_with_companion_scale(self):
        rng = random.Random(2)
        codes = [rng.randrange(3) for _ in range(64)]
        payload = pack_sequential(codes)
        weight_scale = 4.0  # "divide the projection output by it" -- stored multiplier is its inverse
        gguf_bytes = build_synthetic_gguf(
            [("attn.w", GGML_TYPE_I2_S, payload, 64)],
            extra_f32={"attn.w_scale": weight_scale},
        )
        path = self._write_temp_gguf(gguf_bytes)
        entries = gguf_to_irpa.convert(path, layout="sequential")

        self.assertEqual(1, len(entries))
        decoded_scale = struct.unpack("<f", entries[0].data[-4:])[0]
        self.assertAlmostEqual(1.0 / weight_scale, decoded_scale, places=6)
        self.assertEqual(payload, entries[0].data[:-4])

    def test_no_i2s_tensors_raises(self):
        gguf_bytes = build_synthetic_gguf([])
        # A file with zero tensors is degenerate but exercises the same path
        # as "no I2_S tensors present".
        path = self._write_temp_gguf(gguf_bytes)
        with self.assertRaises(ValueError):
            gguf_to_irpa.convert(path, layout="group_128")

    def test_byte_code_3_fails_fast(self):
        payload = bytes([0xC0])  # bit-pair 3 in the first two-bit lane
        with self.assertRaises(ValueError):
            i2s.to_sequential_payload(payload, 4, i2s.SEQUENTIAL)


class IrpaWriterTest(unittest.TestCase):
    def test_header_and_single_entry_layout(self):
        entries = [irpa_writer.IrpaEntry(key="w", data=b"\x01\x02\x03\x04")]
        buf = io.BytesIO()
        irpa_writer.write(entries, buf)
        data = buf.getvalue()

        magic, ver_major, ver_minor = struct.unpack_from("<IHH", data, 0)
        self.assertEqual(irpa_writer.MAGIC, magic)
        self.assertEqual(0, ver_major)
        self.assertEqual(0, ver_minor)
        header_size, next_header, flags, entry_count = struct.unpack_from("<QQQQ", data, 8)
        self.assertEqual(40, header_size)
        self.assertEqual(0, next_header)
        self.assertEqual(0, flags)
        self.assertEqual(1, entry_count)

        entry_off, entry_len, meta_off, meta_len, storage_off, storage_len = struct.unpack_from("<QQQQQQ", data, 40)
        self.assertEqual(96, entry_off)  # align_up(88, 16)
        self.assertEqual(80, entry_len)
        self.assertEqual(96 + 80, meta_off)
        self.assertEqual(1, meta_len)  # key "w"
        self.assertEqual(irpa_writer._align_up(meta_off + meta_len, 64), storage_off)
        self.assertEqual(4, storage_len)

        # Entry record, at entry_off.
        entry_size, entry_type = struct.unpack_from("<QI", data, entry_off)
        self.assertEqual(80, entry_size)
        self.assertEqual(irpa_writer.ENTRY_TYPE_DATA, entry_type)
        (name_off, name_len, meta_entry_off, meta_entry_len, min_align, e_storage_off, e_storage_len) = struct.unpack_from(
            "<QQQQQQQ", data, entry_off + 24  # +16: entry_size(8)+type(4)+pad(4); +8 more skips `flags`
        )
        self.assertEqual(0, name_off)
        self.assertEqual(1, name_len)
        self.assertEqual(0, meta_entry_off)
        self.assertEqual(0, meta_entry_len)
        self.assertEqual(64, min_align)
        self.assertEqual(0, e_storage_off)
        self.assertEqual(4, e_storage_len)

        self.assertEqual(b"w", data[meta_off : meta_off + 1])
        self.assertEqual(b"\x01\x02\x03\x04", data[storage_off : storage_off + 4])

    def test_rejects_empty_entries(self):
        with self.assertRaises(ValueError):
            irpa_writer.write([], io.BytesIO())


if __name__ == "__main__":
    unittest.main()

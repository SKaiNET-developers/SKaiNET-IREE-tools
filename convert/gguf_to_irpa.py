#!/usr/bin/env python3
"""Convert a GGUF file's I2_S (ternary/BitNet) tensors into an IREE
parameter archive (`.irpa`), ready for `iree-compile
--iree-opt-import-parameters=<out>.irpa`.

Every I2_S tensor is repacked into the sequential BITNET_B1_58 payload
order with its per-tensor FP32 scale folded into a trailing 4 bytes --
exactly the buffer SKaiNET core's `BitNetB158TensorData` expects, and the
same repack the eager-exec loader does at load time (see SKaiNET's #1140,
#1202, #1203, #1207). Running it here, once, ahead of compilation, is the
IREE-side counterpart to SKaiNET core's `I2sAotConverter` (#1210): a build
that owns its model pipeline never pays a runtime repack cost, on either
execution path.

Scope: this tool only extracts I2_S tensors into the archive. A real
model's other weights (Q4_K, F16 embeddings, etc.) and its StableHLO
graph are a separate concern -- authored by whatever produces the `.mlir`
this archive's entries are referenced from (`#flow.parameter.named<...>`
in SKaiNET core's own export, or hand-written for a standalone test; see
`verify/verify-vmfb.sh` for the shape of a minimal one). This tool does
not attempt to reconstruct a full model export.

Usage:
    python3 convert/gguf_to_irpa.py model.gguf model.irpa --layout group_128
"""

from __future__ import annotations

import argparse
import sys

from gguf_reader import GGML_TYPE_I2_S, GgufFile
from i2s import resolve_scale, to_sequential_payload, with_scale
from irpa_writer import IrpaEntry, write


def convert(gguf_path: str, layout: str) -> list[IrpaEntry]:
    """Build the list of `.irpa` entries for every I2_S tensor in [gguf_path]."""
    entries: list[IrpaEntry] = []
    with GgufFile.open(gguf_path) as gguf:
        i2s_tensors = [t for t in gguf.tensors if t.ggml_type == GGML_TYPE_I2_S]
        if not i2s_tensors:
            raise ValueError(f"{gguf_path} has no I2_S tensors -- nothing to convert")
        for tensor in i2s_tensors:
            scale = resolve_scale(gguf, tensor, layout)
            raw_payload = gguf.read_at(tensor.absolute_data_offset, tensor.n_bytes)
            sequential = to_sequential_payload(raw_payload, tensor.n_elements, layout)
            entries.append(IrpaEntry(key=tensor.name, data=with_scale(sequential, scale)))
    return entries


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("gguf_path", help="source GGUF file")
    parser.add_argument("irpa_path", help="output .irpa path")
    parser.add_argument(
        "--layout",
        choices=("group_128", "group_64", "sequential"),
        default="group_128",
        help="bit order the source file's I2_S tensors are already in (a property of the "
        "converter that wrote the file, not recoverable from its bytes -- group_128 is "
        "BitNet.cpp's x86/AVX pipeline, the common case for published GGUFs; default: group_128)",
    )
    args = parser.parse_args(argv)

    entries = convert(args.gguf_path, args.layout)
    with open(args.irpa_path, "wb") as sink:
        write(entries, sink)

    names = ", ".join(e.key for e in entries)
    print(f"wrote {args.irpa_path}: {len(entries)} I2_S tensor(s) -- {names}")
    return 0


if __name__ == "__main__":
    sys.exit(main())

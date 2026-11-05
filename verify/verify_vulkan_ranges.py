#!/usr/bin/env python3
"""Fail-closed IREE 3.11 VM bytecode binding-range audit; never opens a HAL device.

The CLI generates both disassemblies from one unchanged VMFB using the supplied
pinned dump executable. This is a narrow constant analysis, not a GPU verifier.
Unsupported imports, control flow or range expressions make the result unverified.
"""
from __future__ import annotations
import argparse
from collections import deque
import hashlib
import importlib.metadata
import json
from pathlib import Path
import re
import shutil
import struct
import subprocess
import sys

VERSION = "3.11.0"
# ABI source: https://github.com/iree-org/iree/blob/e4a3b0405d7d23554da26403658d0e8c3c5ecf25/runtime/src/iree/modules/io/parameters/module.c
# key table: u32 offset/length; spans: u64 parameter_offset/buffer_offset/length.
# Parameter providers may return subspans of larger allocations; these spans do
# not prove the size of physical provider backing allocations.
PARAMETER_ABI_REVISION = "e4a3b0405d7d23554da26403658d0e8c3c5ecf25"
IMPORTS = {
    "hal.buffer.assert": "0rrrIii_v", "hal.buffer_view.create": "0rIIiiCID_r",
    "hal.buffer_view.assert": "0rriiCID_v", "hal.buffer_view.buffer": "0r_r",
    "hal.command_buffer.create": "0riiIi_r", "hal.command_buffer.finalize": "0r_v",
    "hal.command_buffer.execution_barrier": "0riiI_v", "hal.command_buffer.dispatch": "0rriiiiICiDCiirIID_v",
    "hal.device.allocator": "0r_r", "hal.device.query.i64": "0rrr_iI",
    "hal.device.queue.alloca": "0rIrrIiiII_r", "hal.device.queue.dealloca": "0rIrrrI_v",
    "hal.device.queue.execute": "0rIrrrI_v", "hal.device.queue.execute.indirect": "0rIrrrICrIID_v",
    "hal.devices.count": "0v_i", "hal.devices.get": "0i_r", "hal.executable.create": "0rIrrr_r",
    "hal.fence.create": "0rI_r", "hal.fence.join": "0ICrD_r", "hal.fence.await": "0iICrD_i",
    "io_parameters.load": "0rIrrrIiirrr_r",
}
REGISTER = re.compile(r"%([iRr])(\d+)(?::(\d+))?")
CALL = re.compile(r"(vm\.call(?:\.variadic)?(?:\.yieldable)?) @([\w.]+)\(([^)]*)\)")
FUNCTION = re.compile(r"^// Disassembly: (.+) \(#(\d+)\)$", re.M)
INSTRUCTION = re.compile(r"^\[([0-9A-Fa-f]+)\]\s+(.*?)\s*$", re.M)
BRANCH = re.compile(r"\^([0-9A-Fa-f]+)\(([^)]*)\)")


def sha(data): return hashlib.sha256(data).hexdigest()
def identity(path):
    data = path.read_bytes()
    return {"file": path.name, "sha256": sha(data), "size_bytes": len(data)}


def strict_json(data):
    def pairs(items):
        out = {}
        for k, v in items:
            if k in out: raise ValueError(f"Duplicate JSON key: {k}")
            out[k] = v
        return out
    return json.loads(data, object_pairs_hook=pairs, parse_constant=lambda x: (_ for _ in ()).throw(ValueError(x)))


def reg(token):
    m = REGISTER.fullmatch(token.strip())
    if not m: raise ValueError(f"Unsupported register: {token}")
    return m.group(1).lower(), int(m.group(2)), int(m.group(3)) if m.group(3) else None


def read(state, token, width=32):
    kind, index, end = reg(token)
    if kind == "r": return state.get((kind, index))
    if end is not None and end != index + 1: raise ValueError("Non-contiguous integer register pair")
    low = state.get(("i", index))
    if width == 32 and end is None: return low
    high = state.get(("i", index + 1))
    return None if low is None or high is None else low | (high << 32)


def write(state, token, value, width=32):
    kind, index, end = reg(token)
    if kind == "r":
        state.pop((kind, index), None)
        if value is not None: state[kind, index] = value
        return
    if end is not None: width = 64
    for offset in range(width // 32):
        key = ("i", index + offset)
        state.pop(key, None)
        if value is not None: state[key] = (value >> (offset * 32)) & 0xFFFFFFFF


def split_instruction(text):
    text = text.split("  //", 1)[0]
    if re.match(r"^%[iRr]\d+(?::\d+)?(?:, %[iRr]\d+(?::\d+)?)* = ", text):
        lhs, rhs = text.split(" = ", 1)
        return [x.strip() for x in lhs.split(",")], rhs
    return [], text


def transfer(state, instruction, imports):
    """Physical integer slots are tracked individually, including overlapping i64 writes."""
    state = state.copy()
    dest, rhs = split_instruction(instruction)
    call = CALL.search(rhs)
    if call:
        name, args = call.group(2), call.group(3)
        for token in REGISTER.findall(args):
            if token[0] == "R": state.pop(("r", int(token[1])), None)
        returns = imports.get(name, "_" + "I" * len(dest)).split("_", 1)[-1]
        if returns == "v": returns = ""
        if dest and len(dest) != len(returns): raise ValueError(f"Unsupported call results: {name}")
        for token, kind in zip(dest, returns): write(state, token, None, 64 if kind == "I" else 32)
        return state
    const = re.fullmatch(r"vm\.const\.(i32|i64)(\.zero)?(?: (-?\d+))?", rhs)
    if const:
        if len(dest) != 1: raise ValueError("Invalid constant destination")
        write(state, dest[0], 0 if const.group(2) else int(const.group(3)), int(const.group(1)[1:]))
        return state
    rodata = re.match(r"vm\.const\.ref\.rodata (\d+)", rhs)
    if rodata:
        write(state, dest[0], ("rodata", int(rodata.group(1))))
        return state
    if rhs == "vm.const.ref.zero":
        write(state, dest[0], ("null",))
        return state
    # Arithmetic is deliberately not inferred: unknown values propagate through
    # joins and branch remaps. Current fixed graphs use literal range constants.
    known = ("vm.cmp.", "vm.select.", "vm.add.", "vm.ext.", "vm.trunc.", "vm.and.", "vm.xor.",
             "vm.global.load.ref", "vm.global.store.ref", "vm.list.get.ref", "vm.discard.refs",
             "vm.br ", "vm.cond_br ", "vm.fail ", "vm.return")
    if not rhs.startswith(known): raise ValueError(f"Unsupported VM instruction: {rhs}")
    if not rhs.startswith(("vm.br ", "vm.cond_br ")):
        for kind, index, _ in REGISTER.findall(rhs):
            if kind == "R" or (rhs.startswith("vm.discard.refs") and kind == "r"):
                state.pop(("r", int(index)), None)
    for token in dest: write(state, token, None)
    return state


def parse_functions(text, flat):
    functions = []
    matches = list(FUNCTION.finditer(text))
    descriptors = flat.get("function_descriptors", [])
    if len(matches) != len(descriptors) or not matches: raise ValueError("Disassembly function inventory differs from VMFB")
    for i, match in enumerate(matches):
        ordinal = int(match.group(2))
        if ordinal != i: raise ValueError("Non-sequential function ordinals")
        section = text[match.end():matches[i + 1].start() if i + 1 < len(matches) else len(text)]
        blocks, current = {}, None
        for line in INSTRUCTION.finditer(section):
            address, instruction = int(line.group(1), 16), line.group(2)
            if instruction == "<block>":
                if address in blocks: raise ValueError("Duplicate block address")
                current = []
                blocks[address] = current
            else:
                if current is None: raise ValueError("Instruction outside block")
                current.append((address, instruction))
        if len(blocks) != descriptors[i]["block_count"] or not blocks: raise ValueError("Incomplete block inventory")
        functions.append((ordinal, match.group(1), blocks))
    return functions


def edge_state(state, remaps):
    answer = state.copy()
    assignments = []
    for item in remaps.split(",") if remaps else []:
        item = item.strip()
        if "->" in item:
            source, target = item.split("->")
            assignments.append((target, read(state, source)))
            if source.startswith("%R"):
                answer.pop(("r", reg(source)[1]), None)
        else:
            # A yieldable import result is newly written at the successor.
            assignments.append((item, None))
    for target, value in assignments: write(answer, target, value)
    return answer


def analyze_states(blocks, imports):
    first = next(iter(blocks))
    incoming, pending = {first: {}}, deque([first])
    iterations = 0
    while pending:
        iterations += 1
        if iterations > len(blocks) * 256: raise ValueError("Dataflow did not converge")
        start = pending.popleft()
        state = incoming[start]
        lines = blocks[start]
        if not lines: raise ValueError("Empty basic block")
        for _, instruction in lines: state = transfer(state, instruction, imports)
        _, terminal = split_instruction(lines[-1][1])
        targets = BRANCH.findall(terminal)
        if targets:
            if not terminal.startswith(("vm.br ", "vm.cond_br ", "vm.call.variadic.yieldable ")):
                raise ValueError("Unsupported control-flow terminator")
            for address, remaps in targets:
                target = int(address, 16)
                if target not in blocks: raise ValueError("Branch target missing from disassembly")
                incoming_edge = edge_state(state, remaps)
                prior = incoming.get(target)
                merged = incoming_edge if prior is None else {k: v for k, v in prior.items() if incoming_edge.get(k) == v}
                if prior is None or merged != prior:
                    incoming[target] = merged
                    pending.append(target)
        elif not terminal.startswith(("vm.return", "vm.fail ")):
            raise ValueError("Block lacks a recognized terminator")
    return incoming


def audit_dump(text, flat, *, max_binding_bytes=64 * 1024 * 1024, max_allocation_bytes=None,
               max_workgroup_counts=None):
    findings, unresolved, ranges, allocations, parameters, dispatches = [], [], [], [], [], []
    imports = {entry["full_name"]: entry["signature"]["calling_convention"] for entry in flat.get("imported_functions", [])}
    for name, signature in imports.items():
        if IMPORTS.get(name) != signature: unresolved.append({"reason": "unsupported_import_or_signature", "name": name, "signature": signature})
    try: functions = parse_functions(text, flat)
    except (ValueError, KeyError) as error:
        functions = []
        unresolved.append({"reason": "invalid_disassembly", "detail": str(error)})
    rodata = flat.get("rodata_segments", [])
    def record(kind, length, location, offset=0):
        result = dict(location, kind=kind, offset_bytes=offset, length_bytes=length)
        destination = parameters if kind == "parameter_load" else allocations if kind == "allocation" else ranges
        destination.append(result)
        bound = max_allocation_bytes if destination is allocations or destination is parameters else max_binding_bytes
        if length is None or offset is None:
            unresolved.append(dict(location, reason="unresolved_" + kind))
        elif length < 0 or offset < 0 or offset > (1 << 63) - 1 or length > (1 << 63) - 1:
            findings.append(dict(result, reason="invalid_negative_or_overflowing_extent"))
        elif bound is not None and length > bound:
            findings.append(dict(result, reason="extent_exceeds_bound", bound_bytes=bound))
    for ordinal, name, blocks in functions:
        base = {"function_ordinal": ordinal, "function_name": name}
        try: incoming = analyze_states(blocks, imports)
        except (ValueError, TypeError, IndexError) as error:
            unresolved.append(dict(base, reason="unsupported_dataflow", detail=str(error)))
            continue
        for start, lines in blocks.items():
            if start not in incoming:
                unresolved.append(dict(base, reason="unreachable_block_not_audited", block=f"{start:08X}"))
                continue
            state = incoming[start]
            for address, instruction in lines:
                location = dict(base, address=f"{address:08X}")
                _, rhs = split_instruction(instruction)
                call = CALL.search(rhs)
                if call:
                    operation = call.group(2)
                    args = [a.strip() for a in call.group(3).split(",") if a.strip()]
                    location["operation"] = operation
                    if operation not in imports and operation not in {item[1] for item in functions}:
                        unresolved.append(dict(location, reason="unknown_internal_or_external_call"))
                    try:
                        if operation == "hal.command_buffer.dispatch":
                            if len(args) < 7: raise ValueError("Incomplete dispatch arguments")
                            counts = [read(state, token) for token in args[3:6]]
                            dispatches.append(dict(location, workgroup_counts=counts))
                            if max_workgroup_counts is not None:
                                if any(v is None for v in counts): unresolved.append(dict(location, reason="unresolved_workgroup_counts"))
                                elif any(v > maximum or v <= 0 for v, maximum in zip(counts, max_workgroup_counts)):
                                    findings.append(dict(location, reason="workgroup_count_exceeds_bound", counts=counts, bounds=list(max_workgroup_counts)))
                            references = [i for i in range(7, len(args)) if reg(args[i])[0] == "r"]
                            if not references: raise ValueError("Dispatch without auditable binding tuples")
                            begin = references[0] - 2
                            if begin < 7 or (len(args) - begin) % 5: raise ValueError("Invalid dispatch binding layout")
                            if any(reg(x)[0] != "i" for x in args[7:begin]): raise ValueError("Invalid push constants")
                            for binding, at in enumerate(range(begin, len(args), 5)):
                                group = args[at:at + 5]
                                if [reg(x)[0] for x in group] != ["i", "i", "r", "i", "i"]: raise ValueError("Invalid dispatch binding tuple")
                                record("dispatch_binding", read(state, group[4], 64), dict(location, binding=binding), read(state, group[3], 64))
                        elif operation == "hal.device.queue.execute.indirect":
                            if len(args) < 9 or (len(args) - 6) % 3: raise ValueError("Invalid indirect binding layout")
                            for binding, at in enumerate(range(6, len(args), 3)):
                                if [reg(x)[0] for x in args[at:at + 3]] != ["r", "i", "i"]: raise ValueError("Invalid indirect binding tuple")
                                record("indirect_binding", read(state, args[at + 2], 64), dict(location, binding=binding), read(state, args[at + 1], 64))
                        elif operation == "hal.device.queue.alloca":
                            if len(args) != 9: raise ValueError("Invalid allocation arguments")
                            record("allocation", read(state, args[7], 64), location)
                        elif operation == "io_parameters.load":
                            if len(args) != 11: raise ValueError("Invalid parameter-load arguments")
                            tables = []
                            for token in args[8:11]:
                                ref = read(state, token)
                                if not isinstance(ref, tuple) or ref[0] != "rodata": raise ValueError("Dynamic parameter-load table")
                                tables.append(bytes(rodata[ref[1]]["embedded_data"]))
                            names, strings, spans = tables
                            if len(names) % 8 or len(spans) != len(names) // 8 * 24: raise ValueError("Invalid parameter-load table extents")
                            for index, (name_at, name_len) in enumerate(struct.iter_unpack("<II", names)):
                                if name_at + name_len > len(strings): raise ValueError("Invalid parameter name extent")
                                source_offset, target_offset, length = struct.unpack_from("<QQQ", spans, index * 24)
                                parameter = strings[name_at:name_at + name_len].decode("utf-8")
                                record("parameter_load", target_offset + length, dict(location, parameter=parameter,
                                    source_offset_bytes=source_offset, target_offset_bytes=target_offset, loaded_length_bytes=length))
                    except (ValueError, KeyError, IndexError, TypeError, struct.error) as error:
                        unresolved.append(dict(location, reason="unsupported_range_encoding", detail=str(error)))
                state = transfer(state, instruction, imports)
    if not dispatches or not ranges: unresolved.append({"reason": "no_gpu_dispatch_bindings_audited"})
    maximum = lambda items: max((x["length_bytes"] for x in items if x["length_bytes"] is not None), default=None)
    return {"schema": "skainet.iree.vulkan-ranges.v1", "status": "failed" if findings else "unverified" if unresolved else "passed",
            "iree_version": VERSION, "parameter_abi_revision": PARAMETER_ABI_REVISION,
            "policy": {"max_binding_bytes": max_binding_bytes, "max_allocation_bytes": max_allocation_bytes,
                "max_workgroup_counts": max_workgroup_counts}, "function_count": len(functions), "dispatch_count": len(dispatches),
            "binding_range_count": len(ranges), "allocation_count": len(allocations), "max_binding_range_bytes": maximum(ranges),
            "max_allocation_extent_bytes": maximum(allocations), "parameter_buffer_count": len(parameters),
            "max_parameter_buffer_extent_bytes": maximum(parameters), "ranges": ranges, "allocations": allocations,
            "parameter_buffers": parameters,
            "dispatches": dispatches, "findings": findings, "unresolved": unresolved,
            "limits": ["Checks explicit VM HAL buffer bindings and allocations, not shader memory-access correctness or numerical accuracy.",
                       "Buffer allocation extent is independent of maxStorageBufferRange; no allocation ceiling is inferred when omitted.",
                       "Runtime input-buffer ownership, available memory and driver allocation success are not proven.",
                       "Parameter spans prove requested buffer extents only; provider backing allocations may be larger and remain runtime-specific.",
                       "Only listed IREE 3.11 imports and constant range expressions are supported; unsupported cases never pass."]}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--vmfb", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--dump-tool", default="iree-dump-module")
    parser.add_argument("--compiler-pin", required=True, help="Immutable compiler build/image identity, recorded as caller-supplied provenance")
    parser.add_argument("--max-binding-bytes", type=int, default=64 * 1024 * 1024)
    parser.add_argument("--max-allocation-bytes", type=int)
    parser.add_argument("--max-workgroup-counts", type=int, nargs=3)
    args = parser.parse_args()
    if args.max_binding_bytes <= 0 or (args.max_allocation_bytes is not None and args.max_allocation_bytes <= 0): parser.error("Bounds must be positive")
    if args.max_workgroup_counts is not None and any(v <= 0 for v in args.max_workgroup_counts): parser.error("Workgroup limits must be positive")
    if args.output.exists(): parser.error("Output already exists")
    vmfb = args.vmfb.resolve(strict=True)
    tool_name = shutil.which(args.dump_tool)
    if not tool_name: parser.error("Dump tool not found")
    tool = Path(tool_name).resolve(strict=True)
    package_version = importlib.metadata.version("iree-base-compiler")
    if package_version != VERSION: parser.error(f"Requires iree-base-compiler {VERSION}, got {package_version}")
    before, tool_before = identity(vmfb), identity(tool)
    records, outputs = [], []
    for mode in ("all", "flatbuffer-json"):
        path = args.output.with_name(args.output.name + "." + mode + (".json" if mode.endswith("json") else ".txt"))
        command = [str(tool), "--output=" + mode, str(vmfb)]
        with path.open("xb") as stream:
            result = subprocess.run(command, stdout=stream, stderr=subprocess.PIPE, timeout=60)
        if result.returncode: raise RuntimeError(f"Dump failed: {result.stderr.decode(errors='replace')}")
        records.append({"command": command, "exit_code": result.returncode, "artifact": identity(path)})
        outputs.append(path)
    if identity(vmfb) != before or identity(tool) != tool_before: raise RuntimeError("VMFB or dump tool changed during audit")
    report = audit_dump(outputs[0].read_text(), strict_json(outputs[1].read_bytes()), max_binding_bytes=args.max_binding_bytes,
                        max_allocation_bytes=args.max_allocation_bytes, max_workgroup_counts=args.max_workgroup_counts)
    report["inputs"] = {"vmfb": before, "dump_tool": tool_before, "compiler_package_version": package_version,
                        "compiler_pin": args.compiler_pin, "compiler_pin_origin": "caller", "dumps": records,
                        "auditor": identity(Path(__file__).resolve())}
    with args.output.open("x") as stream: json.dump(report, stream, indent=2); stream.write("\n")
    print(json.dumps({k: report[k] for k in ("status", "dispatch_count", "binding_range_count", "max_binding_range_bytes", "max_allocation_extent_bytes")}))
    return 0 if report["status"] == "passed" else 1


if __name__ == "__main__":
    raise SystemExit(main())

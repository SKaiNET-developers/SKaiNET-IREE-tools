import importlib.util
from pathlib import Path
import struct
import unittest

spec = importlib.util.spec_from_file_location('ranges', Path(__file__).with_name('verify_vulkan_ranges.py'))
m = importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)


def function(blocks, ordinal=0):
    text = f'// Disassembly: module.__init (#{ordinal})\n'
    for address, instructions in blocks:
        text += f'[{address:08X}] <block>\n'
        for index, value in enumerate(instructions, 1): text += f'[{address + index:08X}] {value}\n'
    return text


def flat(block_counts, rodata=()):
    return {'function_descriptors': [{'block_count': n} for n in block_counts],
            'imported_functions': [{'full_name': k, 'signature': {'calling_convention': v}} for k, v in m.IMPORTS.items()],
            'rodata_segments': [{'embedded_data': list(b)} for b in rodata]}


PREFIX = ['%i0 = vm.const.i32.zero', '%i1 = vm.const.i32 1', '%i2:3 = vm.const.i64.zero',
          '%i4:5 = vm.const.i64 64', '%i6:7 = vm.const.i64 2048']
DISPATCH = 'vm.call.variadic @hal.command_buffer.dispatch(%r0, %r1, %i0, %i1, %i1, %i1, %i2, %i0, %i0, %r2, %i2, %i4)'
ALLOCATE = '%r4 = vm.call @hal.device.queue.alloca(%r0, %i2, %r1, %r2, %i2, %i0, %i0, %i6, %i2)'


def audit(instructions, **kwargs):
    return m.audit_dump(function([(0, instructions)]), flat([1]), max_binding_bytes=128, **kwargs)


class VulkanRangeAuditTest(unittest.TestCase):
    def test_large_allocation_is_distinct_from_descriptor_range(self):
        instructions = PREFIX + [ALLOCATE, DISPATCH, 'vm.return']
        report = audit(instructions)
        self.assertEqual('passed', report['status'])
        self.assertEqual(64, report['max_binding_range_bytes'])
        self.assertEqual(2048, report['max_allocation_extent_bytes'])
        self.assertEqual('failed', audit(instructions, max_allocation_bytes=1024)['status'])

    def test_all_function_ordinals_including_initializer_are_audited(self):
        first = function([(0, PREFIX + [DISPATCH, 'vm.return'])])
        second = function([(0, PREFIX + ['%i4:5 = vm.const.i64 1024', DISPATCH, 'vm.return'])], 1)
        report = m.audit_dump(first + second, flat([1, 1]), max_binding_bytes=128)
        self.assertEqual('failed', report['status'])
        self.assertEqual([0, 1], [r['function_ordinal'] for r in report['ranges']])
        self.assertEqual(1, report['findings'][0]['function_ordinal'])

    def test_i32_write_overlaps_i64_high_word_and_is_not_stale(self):
        report = audit(PREFIX + ['%i5 = vm.const.i32 1', DISPATCH, 'vm.return'])
        self.assertEqual('failed', report['status'])
        self.assertEqual(2**32 + 64, report['max_binding_range_bytes'])

    def test_opaque_i64_call_overwrites_both_slots(self):
        report = audit(PREFIX + ['%i8, %i4 = vm.call @hal.device.query.i64(%r0, %r1, %r2)', DISPATCH, 'vm.return'])
        self.assertEqual('unverified', report['status'])
        self.assertIsNone(report['ranges'][0]['length_bytes'])

    def test_cfg_join_and_parallel_branch_remapping_fail_closed(self):
        blocks = [(0, PREFIX + ['vm.cond_br %i0, ^00000100(), ^00000200()']),
                  (0x100, ['%i8 = vm.const.i32 64', 'vm.br ^00000300(%i8->%i4)']),
                  (0x200, ['%i8 = vm.const.i32 1024', 'vm.br ^00000300(%i8->%i4)']),
                  (0x300, [DISPATCH, 'vm.return'])]
        report = m.audit_dump(function(blocks), flat([4]), max_binding_bytes=128)
        self.assertEqual('unverified', report['status'])
        self.assertIsNone(report['ranges'][0]['length_bytes'])
        blocks[2] = (0x200, ['%i8 = vm.const.i32 64', 'vm.br ^00000300(%i8->%i4)'])
        self.assertEqual('passed', m.audit_dump(function(blocks), flat([4]), max_binding_bytes=128)['status'])

    def test_loop_fixed_point_and_unknown_arithmetic(self):
        blocks = [(0, PREFIX + ['vm.br ^00000100()']),
                  (0x100, [DISPATCH, 'vm.cond_br %i0, ^00000100(), ^00000200()']),
                  (0x200, ['vm.return'])]
        self.assertEqual('passed', m.audit_dump(function(blocks), flat([3]), max_binding_bytes=128)['status'])
        report = audit(PREFIX + ['%i4:5 = vm.add.i64 %i4:5, %i6:7', DISPATCH, 'vm.return'])
        self.assertEqual('unverified', report['status'])

    def test_packed_parameter_span_extents_and_malformed_tables(self):
        rodata = [struct.pack('<II', 0, 3), b'key', struct.pack('<QQQ', 12, 16, 64)]
        instructions = PREFIX + ['%r8 = vm.const.ref.rodata 0', '%r9 = vm.const.ref.rodata 1', '%r10 = vm.const.ref.rodata 2',
            '%r11 = vm.call @io_parameters.load(%r0, %i2, %r1, %r2, %r3, %i2, %i0, %i0, %R8, %R9, %R10)', DISPATCH, 'vm.return']
        report = m.audit_dump(function([(0, instructions)]), flat([1], rodata), max_binding_bytes=128, max_allocation_bytes=70)
        self.assertEqual('failed', report['status'])
        self.assertEqual(80, report['parameter_buffers'][0]['length_bytes'])
        self.assertEqual(12, report['parameter_buffers'][0]['source_offset_bytes'])
        self.assertEqual([], report['allocations'])
        rodata[-1] = rodata[-1][:-1]
        self.assertEqual('unverified', m.audit_dump(function([(0, instructions)]), flat([1], rodata))['status'])

    def test_indirect_execution_bindings_and_invalid_layout(self):
        indirect = 'vm.call.variadic @hal.device.queue.execute.indirect(%r0, %i2, %r1, %r2, %r3, %i2, %r4, %i2, %i6)'
        report = audit(PREFIX + [DISPATCH, indirect, 'vm.return'])
        self.assertEqual('failed', report['status'])
        self.assertEqual('indirect_binding', report['findings'][0]['kind'])
        self.assertEqual('unverified', audit(PREFIX + [DISPATCH[:-1] + ', %i0)', 'vm.return'])['status'])

    def test_discarded_or_moved_rodata_identity_is_not_reused(self):
        state = {('r', 1): ('rodata', 4), ('r', 2): ('rodata', 5)}
        self.assertNotIn(('r', 1), m.transfer(state, 'vm.discard.refs %r1', m.IMPORTS))
        self.assertNotIn(('r', 1), m.transfer(state, 'vm.global.store.ref %R1, .refs[0] : !vm.buffer', m.IMPORTS))
        moved = m.edge_state(state, '%R1->%r2, %r2->%r3')
        self.assertNotIn(('r', 1), moved)
        self.assertEqual(('rodata', 4), moved['r', 2])
        self.assertEqual(('rodata', 5), moved['r', 3])

    def test_workgroup_counts_are_separate_mandatory_when_supplied(self):
        report = audit(PREFIX + ['%i1 = vm.const.i32 65536', DISPATCH, 'vm.return'], max_workgroup_counts=[65535]*3)
        self.assertEqual('failed', report['status'])
        self.assertEqual('workgroup_count_exceeds_bound', report['findings'][0]['reason'])
        unknown = audit(PREFIX + ['%i1 = vm.call @hal.devices.count()', DISPATCH, 'vm.return'], max_workgroup_counts=[65535]*3)
        self.assertEqual('unverified', unknown['status'])

    def test_missing_function_unknown_import_and_unknown_control_flow_do_not_pass(self):
        text = function([(0, PREFIX + [DISPATCH, 'vm.return'])])
        self.assertEqual('unverified', m.audit_dump(text, flat([1, 1]))['status'])
        metadata = flat([1]); metadata['imported_functions'][0]['signature']['calling_convention'] = '0r_v'
        self.assertEqual('unverified', m.audit_dump(text, metadata)['status'])
        self.assertEqual('unverified', audit(PREFIX + [DISPATCH, 'vm.unknown.branch ^00000000()'])['status'])
        self.assertEqual('unverified', audit(PREFIX + ['vm.return'])['status'])

    def test_failure_string_with_equals_cannot_be_parsed_as_register_assignment(self):
        blocks = [(0, PREFIX + [DISPATCH, 'vm.cond_br %i0, ^00000100(), ^00000200()']),
                  (0x100, ['vm.return']), (0x200, ['vm.fail %i0, "device target = unsupported"'])]
        self.assertEqual('passed', m.audit_dump(function(blocks), flat([3]))['status'])


if __name__ == '__main__': unittest.main()

"""演示条带编码、擦除恢复、校验与故障域消费。"""

import os
import tempfile

from . import Layout, Stripe, Unrecoverable, assign, domain_margins, dumps, encode, loads, read_range, recover, repair, scrub
from . import archive as arc
from .archive import (
    HEADER_SIZE,
    RECORD_HEADER_SIZE,
    SLOT_ID_SIZE,
    MAGIC,
    ARCHIVE_VERSION,
    build_archive,
    diagnose_archive,
    recover_archive,
)
from .checkpoint import open_checkpoint, publish_checkpoint, try_publish_checkpoint
from .generator import systematic
from .rank import rank

DATA = bytes(range(73))
LAYOUT = Layout(3, 2, 8)

def expect_error(operation, kind=ValueError):
    try:
        operation()
    except kind as exc:
        return str(exc)
    raise AssertionError('expected rejection')

def encode_case():
    bundle = encode(DATA, LAYOUT)
    assert len(bundle.shards) == 20 and bundle.shards[0].data == DATA[:8]
    assert bundle.shards[15].data == bytes([72]) + bytes(7)
    return {'size': bundle.manifest.size, 'stripes': len(bundle.manifest.hashes), 'slots': len(bundle.shards),
            'invalid': expect_error(lambda: encode(DATA, Layout(0, 2, 8)))}

def decode_case():
    bundle = encode(DATA, LAYOUT)
    available = [s for s in bundle.shards if s.slot not in (0, 3)]
    assert recover(bundle.manifest, available) == DATA
    return {'bytes': len(DATA), 'verified': True, 'failure': expect_error(
        lambda: recover(bundle.manifest, [s for s in available if s.slot != 1]), Unrecoverable)}

def damage(bundle):
    return [Stripe(s.number,s.slot,b'!' * 8) if (s.number,s.slot)==(0, 1) else s
            for s in bundle.shards if (s.number,s.slot)!=(0, 3)]

def repair_case():
    bundle = encode(DATA, LAYOUT)
    available = damage(bundle)
    patch = repair(bundle.manifest, available)
    assert patch == (bundle.shards[1], bundle.shards[3])
    merged = [s for s in available if (s.number,s.slot)!=(0, 1)] + list(patch)
    assert recover(bundle.manifest, merged) == DATA
    return {'repaired': [s.slot for s in patch], 'bytes': len(DATA), 'failure': expect_error(lambda: repair(bundle.manifest, []))}

def scrub_case():
    bundle = encode(DATA, LAYOUT)
    available = damage(bundle)
    first = scrub(bundle.manifest, available)[0]
    assert first.good == (0,2,4) and first.corrupt == (1,) and first.missing == (3,)
    return {'good': first.good, 'missing': first.missing, 'corrupt': first.corrupt,
            'failure': expect_error(lambda: scrub(bundle.manifest, available + available[:1]))}

def manifest_case():
    bundle = encode(DATA, LAYOUT)
    text = dumps(bundle.manifest)
    assert loads(text) == bundle.manifest and recover(loads(text), bundle.shards) == DATA
    return {'manifest_bytes': len(text), 'failure': expect_error(lambda: loads(text.replace('"version":1','"version":2')))}

def range_case():
    bundle = encode(DATA, LAYOUT)
    actual = read_range(bundle.manifest, [s for s in bundle.shards if s.number in (0,1) and s.slot != 0], 17, 35)
    assert actual == DATA[17:35]
    return {'bytes': len(actual), 'failure': expect_error(lambda: read_range(bundle.manifest, [], 24, 25))}

def domains_case():
    bundle = encode(DATA, LAYOUT)
    placements = assign(LAYOUT, ('A','B','C'))
    margins = domain_margins(LAYOUT, placements)
    assert margins == {'A':0,'B':0,'C':1}
    for domain in margins:
        assert recover(bundle.manifest, [s for s in bundle.shards if placements[s.slot] != domain]) == DATA
    return {'margins': margins, 'failure': expect_error(lambda: assign(LAYOUT, ('A','A')))}

def rank_case():
    matrix = systematic(3,5)
    complete = rank([matrix[0], matrix[3], matrix[4]], 3)
    repeated = rank([matrix[0], matrix[3], matrix[3]], 3)
    assert complete == 3 and repeated == 2
    return {'complete_rank': complete, 'repeated_rank': repeated}

def empty_case():
    bundle = encode(b'', LAYOUT)
    assert not bundle.shards and recover(bundle.manifest, ()) == b''
    return {'slots': len(bundle.shards), 'failure': expect_error(lambda: read_range(bundle.manifest, (), 0, 1))}

def systematic_case():
    bundle = encode(DATA, LAYOUT)
    data_only = [s for s in bundle.shards if s.slot < LAYOUT.data]
    assert recover(bundle.manifest, data_only) == DATA
    return {'parity_reads': 0, 'failure': expect_error(lambda: recover(bundle.manifest, data_only[1:]))}

def archive_case():
    """自包含二进制归档：格式诊断四类坏样本 + 损坏槽恢复 + 同位置原子替换。"""
    layout = Layout(3, 2, 8)
    payload = bytes(range(120))  # 120 = 5 * (3*8)，恰好 5 条带、25 槽
    bundle = encode(payload, layout)
    archived = build_archive(bundle.manifest, bundle.shards)
    assert recover_archive(archived) == payload
    parsed = arc.parse_archive(archived)
    assert parsed.manifest == bundle.manifest and len(parsed.shards) == 25

    manifest_len = len(dumps(bundle.manifest).encode('utf-8'))
    slot0_offset = HEADER_SIZE + RECORD_HEADER_SIZE + manifest_len
    slot_record_len = RECORD_HEADER_SIZE + SLOT_ID_SIZE + layout.width

    # 四类良性变异样本，分别报告稳定原因码
    bad_header = b'BADMAGIC' + archived[8:]
    bad_length = bytearray(archived)
    bad_length[slot0_offset + 2:slot0_offset + 6] = (0xFFFFFFFF).to_bytes(4, 'big')
    duplicate = (archived[:slot0_offset + slot_record_len]
                 + archived[slot0_offset:slot0_offset + slot_record_len]
                 + archived[slot0_offset + slot_record_len:])
    truncated = archived[:len(archived) - 7]
    samples = {
        'bad_header': bad_header,
        'length_out_of_range': bytes(bad_length),
        'duplicate_slot': duplicate,
        'truncated_record': truncated,
    }
    reasons = {name: {key: report[key] for key in ('ok', 'code', 'reason')}
               for name, report in ((name, diagnose_archive(sample)) for name, sample in samples.items())}
    assert all(not report['ok'] and report['code'] == code
               for report, code in zip(reasons.values(),
                                       ('bad_magic', 'length_out_of_range', 'duplicate_slot', 'truncated_record')))

    replacement = {}
    with tempfile.TemporaryDirectory(prefix='sf-archive-demo-') as directory:
        location = os.path.join(directory, 'checkpoint.arc')

        old_payload = b'old checkpoint payload' * 8  # 176 字节，8 条带
        old_bundle = encode(old_payload, layout)
        old_archive = build_archive(old_bundle.manifest, old_bundle.shards)
        old_publish = publish_checkpoint(location, old_archive)
        assert old_publish.ok and old_publish.committed

        # 替换前打开的读者必须固定在旧版本
        pinned_reader = open_checkpoint(location)
        pinned_old = pinned_reader.read()
        assert pinned_old == old_payload

        new_payload = bytes((i * 13 + 5) & 0xFF for i in range(96))  # 4 条带
        new_bundle = encode(new_payload, layout)
        damaged_shards = tuple(
            Stripe(s.number, s.slot, bytes([s.data[0] ^ 0xFF]) + s.data[1:])
            if (s.number, s.slot) == (1, 2) else s
            for s in new_bundle.shards
        )
        new_archive = build_archive(new_bundle.manifest, damaged_shards)
        new_publish = publish_checkpoint(location, new_archive)
        assert new_publish.ok and new_publish.committed
        assert new_publish.report['corrupt_slots'] == [[1, 2]]

        # 已打开的旧读者读完其打开时的完整版本
        replacement['pinned_reader_still_old'] = pinned_reader.read() == old_payload
        pinned_reader.close()

        # 新读者以旧清单及槽语义读取，损坏槽按旧规则恢复
        new_reader = open_checkpoint(location)
        replacement['new_reader_matches_new'] = new_reader.read() == new_payload
        replacement['old_manifest_slot_semantics'] = recover(
            new_reader.manifest, new_reader.shards()) == new_payload
        replacement['corrupt_slots_recovered'] = new_reader.verify().corrupt_slots == ((1, 2),)
        new_reader.close()

        # 失败的替换不得让逻辑位置离开上一次确认版本
        failed = try_publish_checkpoint(location, bad_header)
        replacement['failed_publish_code'] = failed.code
        replacement['failed_publish_reason'] = failed.reason
        replacement['current_after_failure_matches_new'] = open_checkpoint(location).read() == new_payload

        # 超过冗余量的损坏同样拒绝发布并保留当前版本
        dead_shards = tuple(
            Stripe(s.number, s.slot, b'#' * layout.width)
            if s.number == 0 and s.slot in (0, 1, 2) else s
            for s in new_bundle.shards
        )
        dead_archive = build_archive(new_bundle.manifest, dead_shards)
        dead_report = diagnose_archive(dead_archive)
        replacement['unrecoverable_code'] = dead_report['code']
        dead_result = try_publish_checkpoint(location, dead_archive)
        replacement['unrecoverable_publish_code'] = dead_result.code
        replacement['current_after_recovery_failure_matches_new'] = open_checkpoint(location).read() == new_payload
        replacement['no_temp_files'] = not [
            name for name in os.listdir(directory) if name.startswith('.checkpoint.')
        ]

    return {
        'format': {
            'magic': MAGIC.decode('ascii'),
            'version': ARCHIVE_VERSION,
            'header_size': HEADER_SIZE,
            'record_types': {'manifest': arc.RECORD_MANIFEST, 'slot': arc.RECORD_SLOT,
                             'end': f'0x{arc.RECORD_END:02x}'},
            'limits': {'max_stripes': 8192, 'max_slots': 100000, 'max_width': 65536,
                       'max_encoded_bytes': 4 * 1024 * 1024, 'max_archive_bytes': arc.MAX_ARCHIVE_BYTES},
            'end_condition': 'one MANIFEST + exactly slot_count canonical SLOT records + zero-length END, EOF after END',
        },
        'roundtrip': {'payload_bytes': len(payload), 'stripes': len(bundle.manifest.hashes),
                      'slot_records': len(bundle.shards), 'archive_bytes': len(archived),
                      'manifest_bytes': manifest_len, 'verified': True},
        'mutation_reasons': reasons,
        'replacement': replacement,
    }

CASES = {'encode': encode_case, 'decode': decode_case, 'repair': repair_case, 'scrub': scrub_case,
         'manifest': manifest_case, 'range': range_case, 'domains': domains_case, 'rank': rank_case,
         'empty': empty_case, 'systematic': systematic_case, 'archive': archive_case}

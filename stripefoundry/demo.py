"""演示条带编码、擦除恢复、校验与故障域消费。"""

from . import (Layout, Stripe, Unrecoverable, announce, assign, domain_margins, dumps, encode, loads, read_range,
               recover, repair, scrub, supply)
from .session import Failure, NotReady, Session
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

def expect_failure(operation, category):
    try:
        operation()
    except Failure as exc:
        assert exc.category == category, f'expected {category}, got {exc.category}'
        return exc.category
    raise AssertionError('expected failure')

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

def restore_case():
    bundle = encode(DATA, LAYOUT)
    text = dumps(bundle.manifest)
    start, stop = 17, 35
    first, last = 0, 1
    announcement = announce.encode(LAYOUT, len(DATA))
    publish = announcement + text.encode('utf-8')
    records = [supply.encode(shard) for shard in bundle.shards if first <= shard.number <= last]
    stream = b''.join(reversed(records))
    expected = DATA[start:stop]

    def chunks(data, size):
        return [data[index:index + size] for index in range(0, len(data), size)]

    def settle(session):
        confirmation = session.finish_publish()
        session.finish_supply()
        return confirmation, session.result()

    late = Session(start, stop)
    late.feed_publish(publish)
    confirmation = late.finish_publish()
    assert confirmation.layout == LAYOUT and confirmation.size == len(DATA)
    assert confirmation.payload_hash == bundle.manifest.payload_hash
    assert confirmation.hashes == bundle.manifest.hashes[first:last + 1]
    late.feed_supply(stream)
    late.finish_supply()
    assert late.result() == expected

    early = Session(start, stop)
    for piece in chunks(stream, 7):
        early.feed_supply(piece)
    for piece in chunks(publish, 1):
        early.feed_publish(piece)
    assert settle(early) == (confirmation, expected)

    paused = Session(start, stop)
    paused.feed_supply(stream[:11])
    paused.feed_publish(publish[:40])
    paused.feed_supply(stream[11:] + supply.encode(bundle.shards[-1]))
    paused.feed_publish(publish[40:])
    assert settle(paused) == (confirmation, expected)

    def escaped(digest):
        return ''.join('\\u%04x' % ord(char) if index % 8 == 0 else char for index, char in enumerate(digest))

    rows = ['[' + ','.join('"' + escaped(digest) + '"' for digest in row) + ']' for row in bundle.manifest.hashes]
    reordered = ('{\n "hashes": [' + ','.join(rows) + '],\n "size": %d,\n "payload_hash": "%s",\n'
                 ' "layout": [3, 2, 8],\n "versio\\u006e": 1\n}' % (len(DATA), bundle.manifest.payload_hash))
    custom = Session(start, stop)
    for piece in chunks(announcement + reordered.encode('utf-8'), 1):
        custom.feed_publish(piece)
    custom.feed_supply(stream)
    assert settle(custom) == (confirmation, expected)

    def confirm_failure(publish_bytes):
        session = Session(start, stop)
        session.feed_publish(publish_bytes)
        session.finish_publish()

    def deliver_failure(supply_bytes, publish_bytes=publish):
        session = Session(start, stop)
        session.feed_publish(publish_bytes)
        session.finish_publish()
        session.feed_supply(supply_bytes)
        session.finish_supply()
        return session.result()

    duplicated = reordered.replace('"versio\\u006e": 1', '"version": 1, "versio\\u006e": 1')
    tampered = text.replace(bundle.manifest.hashes[0][1], '0' * 64, 1)
    failures = {
        'duplicate_key': expect_failure(lambda: confirm_failure(announcement + duplicated.encode('utf-8')), 'manifest'),
        'unknown_field': expect_failure(lambda: confirm_failure(
            announcement + text.replace('"version":1', '"extra":1,"version":1').encode('utf-8')), 'manifest'),
        'mismatch': expect_failure(lambda: confirm_failure(
            announce.encode(LAYOUT, len(DATA) - 1) + text.encode('utf-8')), 'manifest'),
        'version': expect_failure(lambda: confirm_failure(
            announcement + text.replace('"version":1', '"version":2').encode('utf-8')), 'manifest'),
        'publish_cut': expect_failure(lambda: confirm_failure(publish[:60]), 'truncated'),
        'duplicate_slot': expect_failure(lambda: deliver_failure(stream + records[-1]), 'duplicate'),
        'supply_cut': expect_failure(lambda: deliver_failure(stream + b'\x00\x00\x00'), 'truncated'),
        'insufficient': expect_failure(lambda: deliver_failure(b''.join(records[:2])), 'insufficient'),
        'identity': expect_failure(lambda: deliver_failure(stream, announcement + tampered.encode('utf-8')), 'identity'),
    }

    failed_supply = Session(start, stop)
    failed_supply.feed_supply(stream + records[0])
    failed_supply.feed_publish(publish)
    assert failed_supply.finish_publish() == confirmation
    assert expect_failure(failed_supply.finish_supply, 'duplicate') == 'duplicate'
    assert expect_failure(failed_supply.result, 'duplicate') == 'duplicate'

    def duplicate_session(piece):
        session = Session(start, stop)
        for part in chunks(publish, piece):
            session.feed_publish(part)
        session.finish_publish()
        for part in chunks(stream + records[-1], piece):
            session.feed_supply(part)
        session.finish_supply()
        return session.result()

    consistent = all(expect_failure(lambda: duplicate_session(piece), 'duplicate') == 'duplicate'
                     for piece in (1, 5, 4096))

    empty = Session(24, 24)
    empty.feed_publish(publish)
    assert empty.finish_publish().hashes == ()
    empty.feed_supply(stream)
    empty.finish_supply()
    assert empty.result() == b''

    pending = Session(start, stop)
    pending.feed_publish(publish)
    pending.finish_publish()
    not_ready = False
    try:
        pending.result()
    except NotReady:
        not_ready = True
    assert not_ready

    return {'bytes': len(expected), 'confirmed_stripes': len(confirmation.hashes),
            'consistent': consistent, 'failures': failures}

CASES = {'encode': encode_case, 'decode': decode_case, 'repair': repair_case, 'scrub': scrub_case,
         'manifest': manifest_case, 'range': range_case, 'domains': domains_case, 'rank': rank_case,
         'empty': empty_case, 'systematic': systematic_case, 'restore': restore_case}

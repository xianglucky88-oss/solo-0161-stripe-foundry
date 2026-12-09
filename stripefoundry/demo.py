"""演示条带编码、擦除恢复、校验与故障域消费。"""

from . import Layout, Stripe, Unrecoverable, assign, domain_margins, dumps, encode, loads, read_range, recover, repair, scrub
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

CASES = {'encode': encode_case, 'decode': decode_case, 'repair': repair_case, 'scrub': scrub_case,
         'manifest': manifest_case, 'range': range_case, 'domains': domains_case, 'rank': rank_case,
         'empty': empty_case, 'systematic': systematic_case}

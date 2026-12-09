"""只恢复指定半开字节区间相交的条带。"""

from .collection import index
from .recovery import recover_stripe

def read_range(manifest, shards, start, stop):
    if type(start) is not int or type(stop) is not int or not 0 <= start <= stop <= manifest.size:
        raise ValueError('invalid byte range')
    if start == stop:
        return b''
    span = manifest.layout.span
    first, last = start // span, (stop - 1) // span
    rows = index(manifest, shards)
    data = b''.join(block for i in range(first, last + 1) for block in recover_stripe(manifest, i, rows[i]))
    return data[start - first * span:stop - first * span]

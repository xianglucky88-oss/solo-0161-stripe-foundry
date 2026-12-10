"""编码并校验发布端预告的布局与负载长度。"""

from .budget import check
from .layout import Layout

SIZE = 16

def encode(layout, size):
    if not isinstance(layout, Layout) or type(size) is not int or size < 0:
        raise ValueError('invalid announcement')
    check(size, layout)
    return (layout.data.to_bytes(2, 'big') + layout.parity.to_bytes(2, 'big')
            + layout.width.to_bytes(4, 'big') + size.to_bytes(8, 'big'))

def parse(header):
    if len(header) != SIZE:
        raise ValueError('invalid announcement length')
    layout = Layout(int.from_bytes(header[0:2], 'big'), int.from_bytes(header[2:4], 'big'),
                    int.from_bytes(header[4:8], 'big'))
    size = int.from_bytes(header[8:16], 'big')
    check(size, layout)
    return layout, size

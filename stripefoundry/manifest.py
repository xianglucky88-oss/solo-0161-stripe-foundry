"""验证清单大小、摘要形状与有效负载长度。"""

from dataclasses import dataclass
from .budget import check
from .digest import valid
from .layout import Layout

@dataclass(frozen=True)
class Manifest:
    layout: Layout
    size: int
    payload_hash: str
    hashes: tuple[tuple[str, ...], ...]

    def __post_init__(self):
        if not isinstance(self.layout, Layout) or type(self.size) is not int or not valid(self.payload_hash):
            raise ValueError('invalid payload identity')
        stripes = check(self.size, self.layout)
        if type(self.hashes) is not tuple or len(self.hashes) != stripes:
            raise ValueError('invalid stripe hash count')
        for row in self.hashes:
            if type(row) is not tuple or len(row) != self.layout.slots or not all(map(valid, row)):
                raise ValueError('invalid stripe hashes')

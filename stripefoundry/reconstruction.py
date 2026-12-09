"""将验证通过的槽还原为原始系统数据槽。"""

from .combine import mix
from .generator import systematic
from .inverse import invert

def rebuild(layout, shard_map, selected):
    value = tuple(shard_map[i].data for i in selected)
    if selected == tuple(range(layout.data)):
        return value
    matrix = systematic(layout.data, layout.slots)
    coefficients = invert(tuple(matrix[i] for i in selected))
    return tuple(mix(row, value, layout.width) for row in coefficients)

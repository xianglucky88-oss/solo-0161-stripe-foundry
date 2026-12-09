"""用扩展矩阵解码系统的逆矩阵。"""

from .elimination import reduce_rows

def invert(matrix):
    size = len(matrix)
    extended = [tuple(row) + tuple(int(i == j) for j in range(size)) for i, row in enumerate(matrix)]
    reduced, pivots = reduce_rows(extended, size)
    if len(pivots) != size:
        raise ValueError('singular shard equations')
    return tuple(tuple(row[size:]) for row in reduced)

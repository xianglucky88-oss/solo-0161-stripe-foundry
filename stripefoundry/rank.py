"""核对任意候选所提供的独立方程数。"""

from .elimination import reduce_rows

def rank(rows, columns):
    return len(reduce_rows(rows, columns)[1])

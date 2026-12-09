"""生成消元后的矩阵和实际主元列。"""

from .field import multiply, reciprocal

def reduce_rows(rows, columns):
    rows = [list(row) for row in rows]
    pivots = []
    for column in range(columns):
        target = len(pivots)
        pivot = next((i for i in range(target, len(rows)) if rows[i][column]), None)
        if pivot is None:
            continue
        rows[target], rows[pivot] = rows[pivot], rows[target]
        scale = reciprocal(rows[target][column])
        rows[target] = [multiply(scale, v) for v in rows[target]]
        for i, row in enumerate(rows):
            if i != target and row[column]:
                factor = row[column]
                rows[i] = [v ^ multiply(factor, u) for v, u in zip(row, rows[target])]
        pivots.append(column)
        if len(pivots) == len(rows):
            break
    return rows, tuple(pivots)

"""按有限域系数线性组合定宽字节槽。"""

from .field import multiply

def mix(coefficients, blocks, width):
    output = bytearray(width)
    for coefficient, block in zip(coefficients, blocks, strict=True):
        if coefficient == 0:
            continue
        for index, byte in enumerate(block):
            output[index] ^= multiply(coefficient, byte)
    return bytes(output)

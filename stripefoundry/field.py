"""实现有限域乘法、逆元和幂。"""

from .tables import build

EXP, LOG = build()

def multiply(left, right):
    return EXP[LOG[left] + LOG[right]] if left and right else 0

def reciprocal(value):
    if not value:
        raise ValueError('zero has no field inverse')
    return EXP[255 - LOG[value]]

def power(value, exponent):
    if exponent == 0:
        return 1
    return EXP[(LOG[value] * exponent) % 255] if value else 0

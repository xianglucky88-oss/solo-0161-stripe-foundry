"""构建 GF(256) 的原根幂表和对数表。"""

def build():
    exp = [0] * 510
    log = [0] * 256
    value = 1
    for exponent in range(255):
        exp[exponent] = exp[exponent + 255] = value
        log[value] = exponent
        value <<= 1
        if value & 256:
            value ^= 0x11d
    return tuple(exp), tuple(log)

"""按长短尾规则输出并验证完整负载。"""

from .digest import fingerprint

def reassemble(manifest, stripes):
    payload = b''.join(block for row in stripes for block in row)[:manifest.size]
    if len(payload) != manifest.size or fingerprint(payload) != manifest.payload_hash:
        raise ValueError('payload hash mismatch')
    return payload

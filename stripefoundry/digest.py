"""生成负载摘要及摘要字面校验。"""

import hashlib
import re

def fingerprint(data):
    return hashlib.sha256(data).hexdigest()

def valid(value):
    return isinstance(value, str) and re.fullmatch('[a-f0-9]{64}', value) is not None

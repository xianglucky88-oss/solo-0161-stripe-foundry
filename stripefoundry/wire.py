"""以确定版本和严格字段合同编码归档清单。"""

import json
from .layout import Layout
from .manifest import Manifest

def dumps(manifest):
    layout = manifest.layout
    return json.dumps(dict(version=1, layout=[layout.data, layout.parity, layout.width], size=manifest.size,
                           payload_hash=manifest.payload_hash, hashes=manifest.hashes), separators=(',', ':'), sort_keys=True)

def loads(text):
    if not isinstance(text, str) or len(text) > 16 * 1024 * 1024:
        raise ValueError('invalid manifest input length')
    try:
        record = json.loads(text)
        if set(record) != {'version','layout','size','payload_hash','hashes'} or type(record['version']) is not int or record['version'] != 1:
            raise ValueError('unsupported manifest version or fields')
        layout = record['layout']
        hashes = record['hashes']
        if type(layout) is not list or len(layout) != 3 or type(hashes) is not list or any(type(row) is not list for row in hashes):
            raise ValueError('invalid manifest shape')
        return Manifest(Layout(*layout), record['size'], record['payload_hash'], tuple(map(tuple, hashes)))
    except (KeyError, TypeError, RecursionError) as exc:
        raise ValueError('invalid manifest') from exc

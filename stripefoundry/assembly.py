"""流式校验清单形状并只保留相交条带的槽摘要。"""

from .budget import MAX_STRIPES, check
from .layout import Layout
from .tokens import Tokenizer, Truncated

MAX_TEXT = 16 * 1024 * 1024
KEYS = ('version', 'layout', 'size', 'payload_hash', 'hashes')
_DIGEST = 64
_HEXDIGITS = frozenset('0123456789abcdef')

def _integer(text):
    if any(mark in text for mark in '.eE'):
        raise ValueError('manifest number must be an integer')
    return int(text)

class Assembly:
    """按词法事件装配清单，与请求无关的内容只占固定工作空间。"""

    def __init__(self, layout, size, first, last):
        self._announced_layout = layout
        self._announced_size = size
        self._first = first
        self._last = last
        self._tokenizer = Tokenizer()
        self._state = 'start'
        self._chars = 0
        self._seen = set()
        self._key = None
        self._key_chars = []
        self._key_length = 0
        self._version = None
        self._layout = None
        self._layout_items = []
        self._size = None
        self._payload_hash = None
        self._rows = 0
        self._row_entries = 0
        self._row_counts = []
        self._row_retaining = False
        self._row_digests = None
        self._retained = []
        self._digest_chars = 0
        self._digest_retain = False
        self._digest_buf = None
        self._digest_return = None
        self._result = None

    def feed(self, text):
        self._chars += len(text)
        if self._chars > MAX_TEXT:
            raise ValueError('invalid manifest input length')
        for event in self._tokenizer.feed(text):
            self._handle(event)

    def finish(self):
        for event in self._tokenizer.finish():
            self._handle(event)
        if self._state != 'end':
            raise Truncated('manifest ended before the object closed')
        return self._result

    def _handle(self, event):
        kind = event[0]
        value = event[1] if len(event) > 1 else None
        if kind == 'literal':
            raise ValueError('unexpected literal in manifest')
        getattr(self, '_state_' + self._state)(kind, value)

    def _state_start(self, kind, value):
        if kind != 'open_object':
            raise ValueError('manifest must be a JSON object')
        self._state = 'key_or_close'

    def _begin_key(self, kind):
        if kind != 'string_begin':
            raise ValueError('manifest field must be a string')
        self._key_chars = []
        self._key_length = 0
        self._state = 'key'

    def _state_key_or_close(self, kind, value):
        if kind == 'close_object':
            self._close_object()
            return
        self._begin_key(kind)

    def _state_key_only(self, kind, value):
        self._begin_key(kind)

    def _state_key(self, kind, value):
        if kind == 'string_chars':
            self._key_length += len(value)
            if self._key_length > max(map(len, KEYS)):
                raise ValueError('unknown manifest field')
            self._key_chars.append(value)
            return
        if kind != 'string_end':
            raise ValueError('invalid manifest field')
        key = ''.join(self._key_chars)
        if key in self._seen:
            raise ValueError(f'duplicate manifest field {key!r}')
        if key not in KEYS:
            raise ValueError(f'unknown manifest field {key!r}')
        self._seen.add(key)
        self._key = key
        self._state = 'colon'

    def _state_colon(self, kind, value):
        if kind != 'colon':
            raise ValueError('expected colon after manifest field')
        self._state = 'value'

    def _state_value(self, kind, value):
        if self._key in ('version', 'size'):
            if kind != 'number':
                raise ValueError(f'manifest {self._key} must be an integer')
            number = _integer(value)
            if self._key == 'version':
                self._version = number
            else:
                self._size = number
            self._state = 'after_value'
        elif self._key == 'payload_hash':
            if kind != 'string_begin':
                raise ValueError('manifest payload_hash must be a string')
            self._begin_digest(True, 'after_value')
        elif self._key == 'layout':
            if kind != 'open_array':
                raise ValueError('manifest layout must be an array')
            self._layout_items = []
            self._state = 'layout_value'
        else:
            if kind != 'open_array':
                raise ValueError('manifest hashes must be an array')
            self._state = 'hashes'

    def _state_layout_value(self, kind, value):
        if kind != 'number':
            raise ValueError('manifest layout entries must be integers')
        self._layout_items.append(_integer(value))
        if len(self._layout_items) > 3:
            raise ValueError('manifest layout must have three entries')
        self._state = 'layout_next'

    def _state_layout_next(self, kind, value):
        if kind == 'comma':
            self._state = 'layout_value'
            return
        if kind != 'close_array':
            raise ValueError('invalid manifest layout')
        if len(self._layout_items) != 3:
            raise ValueError('manifest layout must have three entries')
        self._layout = Layout(*self._layout_items)
        self._state = 'after_value'

    def _begin_row(self):
        if self._rows >= MAX_STRIPES:
            raise ValueError('archive exceeds stripe or byte budget')
        self._row_entries = 0
        self._row_retaining = self._first is not None and self._first <= self._rows <= self._last
        self._row_digests = [] if self._row_retaining else None

    def _state_hashes(self, kind, value):
        if kind == 'close_array':
            self._state = 'after_value'
            return
        if kind != 'open_array':
            raise ValueError('manifest hashes rows must be arrays')
        self._begin_row()
        self._state = 'row'

    def _state_hashes_more(self, kind, value):
        if kind != 'open_array':
            raise ValueError('manifest hashes rows must be arrays')
        self._begin_row()
        self._state = 'row'

    def _begin_entry(self, kind):
        if kind != 'string_begin':
            raise ValueError('manifest hashes entries must be strings')
        limit = self._layout.slots if self._layout is not None else 255
        if self._row_entries >= limit:
            raise ValueError('invalid stripe hashes')
        self._row_entries += 1
        self._begin_digest(self._row_retaining, 'row_next')

    def _state_row(self, kind, value):
        if kind == 'close_array':
            self._close_row()
            self._state = 'hashes_next'
            return
        self._begin_entry(kind)

    def _state_row_more(self, kind, value):
        self._begin_entry(kind)

    def _state_row_next(self, kind, value):
        if kind == 'comma':
            self._state = 'row_more'
            return
        if kind != 'close_array':
            raise ValueError('invalid manifest hashes row')
        self._close_row()
        self._state = 'hashes_next'

    def _close_row(self):
        if self._layout is not None and self._row_entries != self._layout.slots:
            raise ValueError('invalid stripe hashes')
        if self._layout is None:
            self._row_counts.append(self._row_entries)
        if self._row_retaining:
            self._retained.append(tuple(self._row_digests))
        self._rows += 1

    def _state_hashes_next(self, kind, value):
        if kind == 'comma':
            self._state = 'hashes_more'
            return
        if kind != 'close_array':
            raise ValueError('invalid manifest hashes')
        self._state = 'after_value'

    def _begin_digest(self, retain, return_state):
        self._digest_chars = 0
        self._digest_retain = retain
        self._digest_buf = [] if retain else None
        self._digest_return = return_state
        self._state = 'digest'

    def _state_digest(self, kind, value):
        if kind == 'string_chars':
            if not _HEXDIGITS.issuperset(value):
                raise ValueError('invalid digest')
            self._digest_chars += len(value)
            if self._digest_chars > _DIGEST:
                raise ValueError('invalid digest')
            if self._digest_retain:
                self._digest_buf.append(value)
            return
        if kind != 'string_end':
            raise ValueError('invalid digest')
        if self._digest_chars != _DIGEST:
            raise ValueError('invalid digest')
        if self._digest_return == 'after_value':
            self._payload_hash = ''.join(self._digest_buf)
        elif self._row_retaining:
            self._row_digests.append(''.join(self._digest_buf))
        self._state = self._digest_return

    def _state_after_value(self, kind, value):
        if kind == 'comma':
            self._state = 'key_only'
            return
        if kind != 'close_object':
            raise ValueError('expected comma or object close')
        self._close_object()

    def _close_object(self):
        if self._seen != set(KEYS):
            raise ValueError('manifest fields incomplete')
        if self._version != 1:
            raise ValueError('unsupported manifest version or fields')
        if self._layout != self._announced_layout or self._size != self._announced_size:
            raise ValueError('manifest disagrees with announcement')
        stripes = check(self._size, self._layout)
        if self._rows != stripes:
            raise ValueError('invalid stripe hash count')
        if any(count != self._layout.slots for count in self._row_counts):
            raise ValueError('invalid stripe hashes')
        self._result = (self._layout, self._size, self._payload_hash, tuple(self._retained))
        self._state = 'end'

    def _state_end(self, kind, value):
        raise ValueError('unexpected content after manifest object')

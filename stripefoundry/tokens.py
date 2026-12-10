"""将分块文本切成 JSON 词法单元并拒绝非法形状。"""

_ESCAPES = {'"': '"', '\\': '\\', '/': '/', 'b': '\b', 'f': '\f', 'n': '\n', 'r': '\r', 't': '\t'}
_DIGITS = frozenset('0123456789')
_HEX = frozenset('0123456789abcdefABCDEF')
_LITERALS = ('true', 'false', 'null')
_WHITESPACE = frozenset(' \t\n\r')
_DELIMITERS = frozenset(' \t\n\r,:]}')
_TERMINAL = frozenset(('zero', 'digits', 'frac_digits', 'exp_digits'))

class Truncated(ValueError):
    """流在结构中途被切断。"""

class Tokenizer:
    """按任意分块接受文本并顺序产出词法事件。"""

    def __init__(self):
        self._state = 'token'
        self._chunk = []
        self._surrogate = None
        self._udigits = []
        self._number = []
        self._number_stage = None
        self._literal = []

    def feed(self, text):
        events = []
        for char in text:
            getattr(self, '_char_' + self._state)(char, events)
        self._flush(events)
        return events

    def finish(self):
        events = []
        if self._state == 'number':
            if self._number_stage not in _TERMINAL:
                raise Truncated('stream ended inside a number')
            events.append(('number', ''.join(self._number)))
        elif self._state == 'literal':
            raise Truncated('stream ended inside a literal')
        elif self._state != 'token':
            raise Truncated('stream ended inside a string')
        self._flush(events)
        return events

    def _flush(self, events):
        if self._chunk:
            events.append(('string_chars', ''.join(self._chunk)))
            self._chunk = []

    def _emit(self, char):
        if self._surrogate is not None:
            self._chunk.append(self._surrogate)
            self._surrogate = None
        self._chunk.append(char)

    def _char_token(self, char, events):
        if char in _WHITESPACE:
            return
        if char == '{':
            events.append(('open_object',))
        elif char == '}':
            events.append(('close_object',))
        elif char == '[':
            events.append(('open_array',))
        elif char == ']':
            events.append(('close_array',))
        elif char == ':':
            events.append(('colon',))
        elif char == ',':
            events.append(('comma',))
        elif char == '"':
            events.append(('string_begin',))
            self._state = 'string'
        elif char == '-' or char in _DIGITS:
            self._number = [char]
            self._number_stage = 'int' if char == '-' else ('zero' if char == '0' else 'digits')
            self._state = 'number'
        elif char in 'tfn':
            self._literal = [char]
            self._state = 'literal'
        else:
            raise ValueError(f'unexpected character {char!r}')

    def _char_string(self, char, events):
        if char == '"':
            if self._surrogate is not None:
                self._chunk.append(self._surrogate)
                self._surrogate = None
            self._flush(events)
            events.append(('string_end',))
            self._state = 'token'
        elif char == '\\':
            self._state = 'escape'
        elif ord(char) < 0x20:
            raise ValueError('invalid control character in string')
        else:
            self._emit(char)

    def _char_escape(self, char, events):
        if char in _ESCAPES:
            self._emit(_ESCAPES[char])
            self._state = 'string'
        elif char == 'u':
            self._udigits = []
            self._state = 'unicode'
        else:
            raise ValueError(f'invalid escape \\{char}')

    def _char_unicode(self, char, events):
        if char not in _HEX:
            raise ValueError('invalid unicode escape')
        self._udigits.append(char)
        if len(self._udigits) < 4:
            return
        self._state = 'string'
        codepoint = int(''.join(self._udigits), 16)
        if 0xD800 <= codepoint <= 0xDBFF:
            if self._surrogate is not None:
                self._chunk.append(self._surrogate)
            self._surrogate = chr(codepoint)
        elif 0xDC00 <= codepoint <= 0xDFFF and self._surrogate is not None:
            high = ord(self._surrogate)
            self._surrogate = None
            self._chunk.append(chr(0x10000 + ((high - 0xD800) << 10) + codepoint - 0xDC00))
        else:
            self._emit(chr(codepoint))

    def _char_number(self, char, events):
        stage = self._number_stage
        if char in _DIGITS:
            if stage == 'int':
                self._number_stage = 'zero' if char == '0' else 'digits'
            elif stage == 'zero':
                raise ValueError('invalid number')
            elif stage == 'frac':
                self._number_stage = 'frac_digits'
            elif stage in ('exp', 'exp_sign'):
                self._number_stage = 'exp_digits'
            self._number.append(char)
        elif char == '.':
            if stage not in ('zero', 'digits'):
                raise ValueError('invalid number')
            self._number_stage = 'frac'
            self._number.append(char)
        elif char in 'eE':
            if stage not in ('zero', 'digits', 'frac_digits'):
                raise ValueError('invalid number')
            self._number_stage = 'exp'
            self._number.append(char)
        elif char in '+-':
            if stage != 'exp':
                raise ValueError('invalid number')
            self._number_stage = 'exp_sign'
            self._number.append(char)
        elif char in _DELIMITERS:
            if stage not in _TERMINAL:
                raise ValueError('invalid number')
            events.append(('number', ''.join(self._number)))
            self._state = 'token'
            self._char_token(char, events)
        else:
            raise ValueError('invalid number')

    def _char_literal(self, char, events):
        self._literal.append(char)
        text = ''.join(self._literal)
        if not any(literal.startswith(text) for literal in _LITERALS):
            raise ValueError(f'unexpected literal {text!r}')
        if text in _LITERALS:
            events.append(('literal', text))
            self._state = 'token'

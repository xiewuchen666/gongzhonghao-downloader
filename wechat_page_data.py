"""Read server-injected WeChat data without executing JavaScript.

Only literal objects/arrays/scalars and the template's numeric ``* 1`` and
literal ``||`` fallbacks are accepted. Functions and arbitrary JS are rejected.
"""
import ast
import re


class LiteralReader:
    def __init__(self, source):
        self.source = source
        self.position = 0

    def space(self):
        while self.position < len(self.source) and self.source[self.position].isspace():
            self.position += 1

    def take(self, token):
        self.space()
        if self.source.startswith(token, self.position):
            self.position += len(token)
            return True
        return False

    def string(self):
        self.space()
        start = self.position
        quote = self.source[start]
        self.position += 1
        while self.position < len(self.source):
            char = self.source[self.position]
            self.position += 1
            if char == "\\":
                self.position += 1
            elif char == quote:
                # literal_eval reads a string only, not executable expressions.
                token = self.source[start:self.position].replace("\\/", "/")
                token = re.sub(r'\\(?:\r\n|\n|\r)', '', token)
                return ast.literal_eval(token)
        raise ValueError("unterminated string")

    def value(self, depth=0):
        if depth > 50:
            raise ValueError("data nesting too deep")
        self.space()
        if self.position >= len(self.source):
            raise ValueError("missing value")
        char = self.source[self.position]
        if char in "\"'":
            result = self.string()
        elif self.take("{"):
            result = {}
            if self.take("}"):
                return result
            while True:
                self.space()
                if self.source[self.position] in "\"'":
                    key = self.string()
                else:
                    match = re.match(r'[A-Za-z_$][\w$]*', self.source[self.position:])
                    if not match:
                        raise ValueError("invalid key")
                    key = match.group()
                    self.position += len(key)
                if not self.take(":"):
                    raise ValueError("missing colon")
                result[key] = self.value(depth + 1)
                if self.take("}"):
                    break
                if not self.take(","):
                    raise ValueError("missing comma")
                if self.take("}"):
                    break
        elif self.take("["):
            result = []
            if self.take("]"):
                return result
            while True:
                result.append(self.value(depth + 1))
                if self.take("]"):
                    break
                if not self.take(","):
                    raise ValueError("missing comma")
                if self.take("]"):
                    break
        else:
            match = re.match(r'(?:-?\d+(?:\.\d+)?|true\b|false\b|null\b|undefined\b)', self.source[self.position:])
            if not match:
                raise ValueError("nonliteral value")
            token = match.group()
            self.position += len(token)
            if token in {"null", "undefined"}:
                result = None
            elif token in {"true", "false"}:
                result = token == "true"
            else:
                result = float(token) if "." in token else int(token)
        if self.take("*"):
            if not self.take("1"):
                raise ValueError("only template numeric conversion is allowed")
            try:
                result = float(result or 0)
            except (ValueError, TypeError):
                # JS evaluates non-numeric `'ENUM' * 1` to NaN (falsy), without failing.
                result = None
            else:
                if result.is_integer():
                    result = int(result)
        if self.take("||"):
            fallback = self.value(depth + 1)
            result = result or fallback
        return result


def server_page_data(source):
    for match in re.finditer(r'\b(?:window\.)?cgiDataNew\s*=\s*', source):
        try:
            value = LiteralReader(source[match.end():]).value()
            if isinstance(value, dict):
                return value
        except (ValueError, SyntaxError, TypeError, IndexError):
            continue
    return {}


def assigned_string(source, name):
    # Avoid matching ==, comparisons, object references or executing functions.
    pattern = r'(?<![\w$])(?:window\.)?' + re.escape(name) + r'\s*=\s*(?!=)'
    for match in re.finditer(pattern, source):
        tail = source[match.end():]
        # Some templates chain: window.msg_title = window.title = '...'.
        tail = re.sub(r'^(?:(?:window\.)?[A-Za-z_$][\w$]*\s*=\s*(?!=))+', '', tail)
        if not tail or (tail[0] not in "\"'" and not tail[0].isdigit()):
            continue
        try:
            value = LiteralReader(tail).value()
            if isinstance(value, str) and value:
                return value
            if isinstance(value, (int, float)) and not isinstance(value, bool):
                return str(value)
        except (ValueError, SyntaxError, TypeError, IndexError):
            continue
    return ""

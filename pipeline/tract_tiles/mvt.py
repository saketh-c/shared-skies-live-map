"""Writes the Mapbox Vector Tile format, version 2.1.

https://github.com/mapbox/vector-tile-spec/tree/master/2.1
"""
from .grid import EXTENT

LINE, POLYGON = 2, 3                                          # kinds of feature
MOVE_ONCE, LINE_TO, CLOSE = (1 << 3) | 1, 2, (1 << 3) | 7     # drawing commands: (repeats << 3) | what


def packed(numbers):
    """Whole numbers in as few bytes as they need: 7 bits each, the top bit says that more follow."""
    out = bytearray()
    for n in numbers:
        while n > 0x7F:
            out.append((n & 0x7F) | 0x80)
            n >>= 7
        out.append(n)
    return bytes(out)


def number(field, value):
    return packed((field << 3, value))


def block(field, data):
    """A field that holds text, packed numbers or a message of its own."""
    return packed(((field << 3) | 2, len(data))) + data


def zigzag(n):
    """Signed to unsigned, so that small steps either way stay small numbers."""
    return n << 1 if n >= 0 else (-n << 1) - 1


def draw(paths, corner, close):
    """The commands that draw rings (close=True) or lines, as steps starting from a tile's corner."""
    out = []
    x, y = corner
    for path in paths:
        px, py = path[0]
        out += (MOVE_ONCE, zigzag(px - x), zigzag(py - y), ((len(path) - 1) << 3) | LINE_TO)
        x, y = px, py
        for px, py in path[1:]:
            out += (zigzag(px - x), zigzag(py - y))
            x, y = px, py
        if close:
            out.append(CLOSE)
    return out


def feature(kind, commands, feature_id=None, tags=()):
    """`tags` pairs the place of a key with the place of its value in the layer's lists."""
    out = b"" if feature_id is None else number(1, feature_id)
    if tags:
        out += block(2, packed(tags))
    return out + number(3, kind) + block(4, packed(commands))


def layer(name, features, keys=(), values=()):
    """One layer; `values` are whole numbers. Nothing at all if it has no features."""
    if not features:
        return b""
    body = [block(1, name.encode())]
    body += [block(2, f) for f in features]
    body += [block(3, key.encode()) for key in keys]
    body += [block(4, number(5, value)) for value in values]
    body += [number(5, EXTENT), number(15, 2)]                # 2 is the version of the format
    return block(3, b"".join(body))

"""Low level reader for Pro Tools session files (.ptx / .ptf).

The file is XOR scrambled after the first 20 bytes and consists of nested blocks:
5A, u16 type, u32 size, then `size` bytes beginning with a u16 content type.
Format knowledge comes from the community's work, notably the ptformat project."""
import struct


def unscramble(raw):
    if len(raw) < 0x20 or raw[1:17] != b"0010111100101011":
        raise ValueError("это не файл сессии Pro Tools")
    kind, value = raw[0x12], raw[0x13]
    if kind == 1:
        mul, sign, shift = 53, 1, 0
    elif kind == 5:
        mul, sign, shift = 11, -1, 12
    else:
        raise ValueError("неизвестный тип шифрования сессии: %d" % kind)
    delta = next((sign * i for i in range(256) if (i * mul) & 0xFF == value), 0) & 0xFF
    key = [(i * delta) & 0xFF for i in range(256)]
    out = bytearray(raw)
    start = 0x14
    while start < len(raw):
        if shift:
            end = min(len(raw), ((start >> 12) + 1) << 12)
            k = key[(start >> 12) & 0xFF]
            if k:
                out[start:end] = raw[start:end].translate(bytes(b ^ k for b in range(256)))
        else:
            end = len(raw)
            for p in range(start, end):
                out[p] ^= key[p & 0xFF]
        start = end
    return bytes(out)


class Block:
    __slots__ = ("type", "ct", "start", "body", "end", "ch", "parent")

    def __init__(self, type_, ct, start, end, parent):
        self.type, self.ct, self.start, self.body, self.end = type_, ct, start, start + 7, end
        self.ch, self.parent = [], parent

    def find(self, ct):
        return [c for c in self.ch if c.ct == ct]

    def walk(self):
        for c in self.ch:
            yield c
            yield from c.walk()


class Session:
    def __init__(self, path):
        with open(path, "rb") as fh:
            self.d = unscramble(fh.read())
        self.e = ">" if self.d[0x11] else "<"
        self.root = Block(0, 0, 0, len(self.d), None)
        self._scan(self.root, 20, len(self.d))

    def u(self, fmt, i):
        return struct.unpack_from(self.e + fmt, self.d, i)[0]

    def le(self, i, n):
        return int.from_bytes(self.d[i:i + n], "little")

    def string(self, i):
        n = self.u("I", i)
        return self.d[i + 4:i + 4 + n].decode("utf-8", "replace")

    def _scan(self, parent, i, end):
        d = self.d
        while True:
            i = d.find(b"\x5a", i, end)
            if i < 0 or i + 9 > end:
                return
            t, size = self.u("H", i + 1), self.u("I", i + 3)
            if t < 0x100 and 2 <= size and i + 7 + size <= end:
                b = Block(t, self.u("H", i + 7), i, i + 7 + size, parent)
                parent.ch.append(b)
                self._scan(b, i + 9, b.end)
                i = b.end
            else:
                i += 1

    def blocks(self, ct):
        return [b for b in self.root.walk() if b.ct == ct]

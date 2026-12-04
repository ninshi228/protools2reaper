"""Draws the toolbar button: a purple disc with a white waveform (own drawing, three states)."""
import os, struct, sys, zlib

BARS = (.22, .46, .30, .68, .40, .56, .24)


def pixel(x, y, light):
    """Colour at a point of the unit square."""
    dx, dy = x - .5, y - .5
    if dx * dx + dy * dy > .43 ** 2:
        return 0, 0, 0, 0
    n = int((x - .17) / (.66 / len(BARS)))
    if 0 <= n < len(BARS):
        centre = .17 + (n + .5) * (.66 / len(BARS))
        half = BARS[n] / 2
        if abs(x - centre) < .027 and abs(dy) < half * .98:
            return 255, 255, 255, 255
    base = (112 - 40 * y, 78 - 30 * y, 210 - 55 * y)
    return tuple(max(0, min(255, int(c * light))) for c in base) + (255,)


def png(path, size):
    rows = []
    for y in range(size):
        row = bytearray([0])
        for state in (1.0, 1.25, .75):
            for x in range(size):
                acc = [0, 0, 0, 0]
                for i in range(4):
                    for j in range(4):
                        r, g, b, a = pixel((x + (i + .5) / 4) / size, (y + (j + .5) / 4) / size, state)
                        for k, v in enumerate((r * a, g * a, b * a, a)):
                            acc[k] += v
                a = acc[3]
                row += bytes([acc[0] // a, acc[1] // a, acc[2] // a, a // 16] if a else [0, 0, 0, 0])
        rows.append(bytes(row))

    def chunk(tag, data):
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data))

    with open(path, "wb") as fh:
        fh.write(b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", size * 3, size, 8, 6, 0, 0, 0))
                 + chunk(b"IDAT", zlib.compress(b"".join(rows), 9)) + chunk(b"IEND", b""))


if __name__ == "__main__":
    root = sys.argv[1] if len(sys.argv) > 1 else os.path.expanduser("~/Library/Application Support/REAPER/Data/toolbar_icons")
    for folder, size in (("", 30), ("150", 45), ("200", 60)):
        os.makedirs(os.path.join(root, folder), exist_ok=True)
        png(os.path.join(root, folder, "toolbar_open_protools.png"), size)

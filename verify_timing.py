"""Check converted timing against a bounce of the same session:

    verify_timing.py "Song.ptx" "Bounce.aif"

Builds a loudness envelope from the converted timeline and correlates it with the bounce."""
import array, math, os, struct, sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from protools2rpp import Converter

H = 200                                                   # envelope points per second
cache = {}


def envelope(path, step=7):
    """Power of the first channel of a 16/24 bit AIFF or WAV."""
    if path in cache:
        return cache[path]
    with open(path, "rb") as f:
        big = f.read(12)[:4] == b"FORM"
        order = ">" if big else "<"
        while True:
            h = f.read(8)
            if len(h) < 8:
                raise ValueError(path)
            tag, n = h[:4], struct.unpack(order + "I", h[4:])[0]
            if tag in (b"COMM", b"fmt "):
                body = f.read(n + (n & 1))
                if big:
                    ch, _, bits = struct.unpack_from(">HIH", body)
                    exp = struct.unpack_from(">H", body, 8)[0] - 16383
                    rate = struct.unpack_from(">Q", body, 10)[0] >> (63 - exp)
                else:
                    _, ch, rate, _, _, bits = struct.unpack_from("<HHIIHH", body)
            elif tag in (b"SSND", b"data"):
                if tag == b"SSND":
                    f.seek(8, 1)
                    n -= 8
                d = f.read(n)
                break
            else:
                f.seek(n + (n & 1), 1)
    w = bits // 8
    align = w * ch
    block = rate // H * align
    out = []
    for s in range(0, len(d) - block + 1, block):
        if big:
            hi, lo = d[s:s + block:align * step], d[s + 1:s + block:align * step]
        else:
            hi, lo = d[s + w - 1:s + block:align * step], d[s + w - 2:s + block:align * step]
        b = bytearray(2 * len(hi))
        b[0::2], b[1::2] = lo[:len(hi)], hi
        a = array.array("h", bytes(b))
        out.append(sum(x * x for x in a) / len(a) / 32768 ** 2)
    cache[path] = out
    return out


def onset(power):
    e = [math.log10(x + 1e-6) for x in power]
    return [max(0.0, e[i] - e[i - 2]) if i >= 2 else 0.0 for i in range(len(e))]


def norm(v):
    m = sum(v) / len(v)
    v = [x - m for x in v]
    s = math.sqrt(sum(x * x for x in v)) or 1
    return [x / s for x in v]


def corr(a, b, lag):
    lo, hi = max(0, -lag), min(len(b), len(a) - lag)
    return sum(map(float.__mul__, b[lo:hi], a[lo + lag:hi + lag]))


def predict(session, skip):
    c = Converter(session)
    rate = c.m.rate
    items = [i for t in c.tracks() for i in t["items"]
             if c.audio(i["wav"])[1] and c.audio(i["wav"])[0] not in skip]
    timeline = [0.0] * (int(max(i["pos"] + i["len"] for i in items) / rate * H) + 2)
    for it in items:
        env = envelope(c.audio(it["wav"])[1])
        pos, off, length = it["pos"] / rate, it["off"] / rate, it["len"] / rate
        a = int(pos * H)
        o = int(round((off - pos + a / H) * H))
        for k in range(int(length * H)):
            if 0 <= o + k < len(env):
                x, g = k / H, 1.0
                if it["fin"] and x < it["fin"] / rate:
                    g *= x * rate / it["fin"]
                if it["fout"] and length - x < it["fout"] / rate:
                    g *= max(0.0, (length - x) * rate / it["fout"])
                timeline[a + k] += env[o + k] * g * g
    return timeline


if __name__ == "__main__":
    session, bounce = sys.argv[1], sys.argv[2]
    name = os.path.basename(bounce)
    # other bounces and references laid out in the session must not predict themselves
    mix = onset(envelope(bounce))
    pred = onset(predict(session, {name} | set(sys.argv[3:])))
    P, M = norm(pred), norm(mix)
    P10 = norm([sum(P[i:i + 10]) for i in range(0, len(P) - 9, 10)])
    M10 = norm([sum(M[i:i + 10]) for i in range(0, len(M) - 9, 10)])
    coarse = sorted(((corr(P10, M10, l), l) for l in range(0, len(P10) - len(M10) // 2)), reverse=True)
    print("bounce %.1f s; coarse peaks (score, timeline second):" % (len(M) / H),
          [(round(v, 3), l / 20) for v, l in coarse[:4]])
    lag = max(((corr(P, M, l), l) for l in range(coarse[0][1] * 10 - 40, coarse[0][1] * 10 + 41)))[1]
    print("bounce starts at %.3f s of the session timeline" % (lag / H))
    W = 20 * H
    for w in range(0, len(M) - W // 2, W):
        seg = norm(M[w:w + W])
        scores = []
        for d in range(-100, 101):
            part = P[lag + w + d:lag + w + d + len(seg)]
            if len(part) == len(seg):
                scores.append((sum(map(float.__mul__, norm(part), seg)), d))
        v, d = max(scores)
        print("  %3d-%3d s: residual %+4d ms, score %.2f" % (w / H, (w + len(seg)) / H, d * 1000 / H, v))

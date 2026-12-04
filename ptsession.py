"""The contents of a Pro Tools session: audio files, clips, fades, clip groups, tracks, tempo.

All positions and lengths are in samples."""
import collections
import struct
from ptfile import Session

ZERO = 0xE8D4A51000                 # origin of tick positions and of positions inside clip groups
TICKS = 960000.0                    # per quarter note


class Model:
    def __init__(self, path):
        s = self.s = Session(path)
        self.warn = collections.Counter()
        found = s.blocks(0x1028)
        if not found:
            raise ValueError("в сессии не найдена частота дискретизации")
        self.rate = s.u("I", found[0].body + 4)
        self._files()
        self._clips()
        self._fades()
        self._groups()
        self._tracks()

    def _top(self, ct):
        return next((b for b in self.s.root.ch if b.ct == ct), None)

    def _list(self, ct, item):
        b = self._top(ct)
        return b.find(item) if b else []

    def _three(self, j):
        """(offset, length, start) packed with their byte widths in the three bytes after j."""
        s = self.s
        o, n, t = (s.d[j + k] >> 4 for k in (1, 2, 3))
        p = j + 5
        return s.le(p, o), s.le(p + o, n), s.le(p + o + n, t)

    def _files(self):
        s = self.s
        wl = self._top(0x1004)
        self.files = []
        if not wl:
            return
        count = s.u("I", wl.body + 2)
        names = wl.find(0x103a)[0]
        j = names.body + 11
        found = []
        while j < names.end - 4 and len(found) < count:
            name = s.string(j)
            j += 4 + s.u("I", j)
            kind = s.d[j:j + 4]
            j += 9
            if kind == b"\0\0\0\0" and "." not in name:
                continue                                # a folder entry, not a file
            found.append(name)
        frames = [s.u("Q", b.body + 8) for b in s.blocks(0x1001)]
        if len(frames) != len(found):
            self.warn["список аудиофайлов прочитан неполностью"] += 1
        self.files = [(n, frames[i] if i < len(frames) else 0) for i, n in enumerate(found)]

    def _clips(self):
        s = self.s
        self.clips = []
        for r in self._list(0x262a, 0x2629):
            k = r.find(0x2628)[0]
            j = k.body + 2
            name = s.string(j)
            off, length, _ = self._three(j + 4 + s.u("I", j))
            self.clips.append((name, off, length, s.u("I", k.end)))

    def _fades(self):
        """(samples before the edit point, total length, kind: 1 crossfade, 2 fade out, 3 fade in)"""
        s = self.s
        self.fades = []
        for b in self._list(0x2630, 0x262f):
            p = b.body + 7
            first, second = s.d[p] & 15, s.d[p] >> 4
            q = p + 3
            self.fades.append((s.le(q, first), s.le(q + first, second), s.d[q + first + second]))

    def _playlist(self, block):
        s = self.s
        out = []
        for e in block.find(0x1050):
            k = e.find(0x104f)[0]
            out.append({"flag": bool(s.u("H", k.body + 2)), "ref": s.u("I", k.body + 4),
                        "pos": s.le(k.body + 9, 5), "group": s.d[k.body + 20] == 1,
                        "fade": s.d[e.end - 1] == 1})
        return out

    def _groups(self):
        """Clip groups. A group belongs to a set, a set points to a layout, a layout lists
        one inner playlist per channel; the group is a window into that playlist."""
        s = self.s
        self.groups, self.inner = [], []
        for g in self._list(0x262c, 0x262b):
            k = g.find(0x2628)[0]
            j = k.body + 2
            name = s.string(j)
            off, length, _ = self._three(j + 4 + s.u("I", j))
            tail = s.d[k.end:g.end]
            self.groups.append({"name": name, "off": off - ZERO, "len": length,
                                "set": int.from_bytes(tail[1:3], "little"),
                                "channel": int.from_bytes(tail[5:7], "little")})
        if not self.groups:
            return
        sets = [s.u("I", b.body + 2) for b in s.blocks(0x2424)[0].find(0x2423)]
        layouts = [[s.u("I", b.body + 7 + 5 * i) for i in range(s.u("I", b.body + 2))]
                   for b in s.blocks(0x2426)[0].find(0x2425)]
        holder = s.blocks(0x2428)[0].find(0x1054)[0]
        for t in holder.find(0x1052):
            items = self._playlist(t)
            for it in items:
                it["pos"] -= ZERO
            self.inner.append(items)
        for g in self.groups:
            try:
                g["playlist"] = layouts[sets[g["set"]]][g["channel"]]
                self.inner[g["playlist"]]
            except IndexError:
                g["playlist"] = None

    def _tracks(self):
        s = self.s
        listed, seen = [], set()
        full = self._top(0x2519)
        for t in (full.find(0x251a) if full else []):
            key = s.d[t.start:t.end]
            if key in seen:
                break
            seen.add(key)
            listed.append((s.u("H", t.body + 2), s.string(t.body + 4)))
        defs = []
        for t in self._list(0x1015, 0x1014):
            j = t.body + 2
            name = s.string(j)
            j += 4 + s.u("I", j) + 1
            defs.append((name, s.u("I", j)))
        active = sum(kind == 0 for kind, _ in listed)
        if [n for k, n in listed if k == 0] != [n for n, _ in defs[:active]]:
            raise ValueError("список дорожек сессии устроен иначе, чем ожидалось")
        self.other_tracks = [n for k, n in listed if k != 0]
        lists = self._list(0x1054, 0x1052)
        self.tracks, i = [], 0
        for name, channels in defs[:active]:
            self.tracks.append((name, [self._playlist(p) for p in lists[i:i + channels]]))
            i += channels
        self.alternates = collections.OrderedDict()
        for name, channels in defs[active:]:
            used = sum(len(p.find(0x1050)) for p in lists[i:i + channels])
            if used:
                self.alternates[name] = used
            i += channels

    # ---------- timeline
    def render(self, entries, origin=0, flagged=False, depth=0):
        """Audio pieces of a playlist, clip groups unfolded and fades attached."""
        out, fades = [], []
        for e in entries:
            pos = origin + e["pos"]
            if e["fade"]:
                if e["ref"] < len(self.fades):
                    fades.append((pos, self.fades[e["ref"]]))
            elif e["group"]:
                g = self.groups[e["ref"]] if e["ref"] < len(self.groups) else None
                if g is None or g["playlist"] is None or depth > 12:
                    self.warn["не удалось развернуть группу клипов"] += 1
                    continue
                inner = self.render(self.inner[g["playlist"]], pos - g["off"], flagged or e["flag"], depth + 1)
                out += self.window(inner, pos, pos + g["len"])
            else:
                if e["ref"] >= len(self.clips):
                    self.warn["событие ссылается на неизвестный клип"] += 1
                    continue
                name, off, length, wav = self.clips[e["ref"]]
                if wav >= len(self.files):
                    self.warn["клип ссылается на неизвестный файл"] += 1
                    continue
                out.append({"pos": pos, "len": length, "off": off, "wav": wav, "name": name,
                            "flag": flagged or e["flag"], "fin": 0, "fout": 0, "finshape": 0, "foutshape": 0})
        for pos, (pre, total, kind) in fades:
            self._apply(out, pos, pre, total, kind)
        return out

    def _apply(self, items, point, pre, total, kind):
        start, end = point - pre, point - pre + total
        left = [i for i in items if abs(i["pos"] + i["len"] - point) <= 1] if kind != 3 else []
        right = [i for i in items if abs(i["pos"] - point) <= 1] if kind != 2 else []
        if not left and not right:
            self.warn["фейд без соседнего клипа (пропущен)"] += 1
        shape = 1 if kind == 1 else 0
        for it in left:
            frames = self.files[it["wav"]][1]
            new = max(0, min(end - it["pos"], frames - it["off"]))
            it["len"] = new
            it["fout"], it["foutshape"] = min(new, total), shape
        for it in right:
            move = min(it["pos"] - start, it["off"])
            it["pos"] -= move
            it["off"] -= move
            it["len"] += move
            it["fin"], it["finshape"] = min(it["len"], end - it["pos"]), shape

    @staticmethod
    def window(items, lo, hi):
        out = []
        for it in items:
            a, b = max(it["pos"], lo), min(it["pos"] + it["len"], hi)
            if b <= a:
                continue
            cut, tail = a - it["pos"], it["pos"] + it["len"] - b
            out.append(dict(it, pos=a, off=it["off"] + cut, len=b - a,
                            fin=max(0, it["fin"] - cut), fout=max(0, it["fout"] - tail)))
        return out

    # ---------- tempo and markers
    def tempo(self):
        """[(position in quarters, quarter notes per minute)] in order."""
        s = self.s
        out = []
        for b in s.blocks(0x2028)[:1]:
            i = s.d.find(b"TMS", b.start, b.end)
            while i >= 0:
                p = i + 19                          # u40 position in ticks, tempo at +10
                ticks = s.le(p, 5) - ZERO
                bpm = struct.unpack_from("<d", s.d, p + 10)[0]
                beat = s.u("I", p + 18)             # ticks in the beat the tempo counts
                if ticks >= 0 and 20 <= bpm <= 400 and 0 < beat <= 4 * TICKS:
                    out.append((ticks / TICKS, bpm * beat / TICKS))
                i = s.d.find(b"TMS", i + 3, b.end)
        return sorted(out) or [(0.0, 120.0)]

    def markers(self):
        """[(seconds, name)] of the memory locations."""
        s, tempo = self.s, self.tempo()
        out = []
        for holder in s.blocks(0x2030)[:1]:
            for c in holder.find(0x2077):
                j = c.start + 15
                n = s.u("I", j)
                ticks = s.le(j + 4 + n, 5) - ZERO
                if n < 256 and 0 <= ticks < 10 ** 11:
                    out.append((self.seconds(ticks / TICKS, tempo), s.string(j)))
        return sorted(out)

    def seconds(self, beat, tempo):
        t, (b0, bpm) = 0.0, tempo[0]
        for b1, nxt in tempo[1:]:
            if beat <= b1:
                break
            t += (b1 - b0) * 60 / bpm
            b0, bpm = b1, nxt
        return t + (beat - b0) * 60 / bpm

#!/usr/bin/python3
"""Convert a Pro Tools session (.ptx / .ptf) into a REAPER project.

    protools2rpp.py "Song.ptx" [-o out.rpp]

The session and its audio are only read. The .rpp and a text report are written
next to the session (or to -o). Reverse engineered and tested on Pro Tools HD 10
sessions."""
import argparse, collections, os, struct, sys, unicodedata

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from ptsession import Model


def nfc(name):
    return unicodedata.normalize("NFC", name).lower()


def channels_of(path):
    """Channel count from a WAV or AIFF header."""
    with open(path, "rb") as fh:
        head = fh.read(12)
        order = ">" if head[:4] == b"FORM" else "<"
        want = b"COMM" if order == ">" else b"fmt "
        while True:
            h = fh.read(8)
            if len(h) < 8:
                return 1
            size = struct.unpack(order + "I", h[4:])[0]
            if h[:4] == want:
                body = fh.read(4)
                return struct.unpack(order + "H", body[:2] if order == ">" else body[2:4])[0]
            fh.seek(size + (size & 1), 1)


def resolve_overlaps(items):
    """A Pro Tools playlist plays one clip at a time, REAPER plays all. Items are in
    playlist order (later = on top). A matched fade pair is a crossfade and stays."""
    cut = 0
    done = []
    for top in items:
        s, e = top["pos"], top["pos"] + top["len"]
        kept = []
        for low in done:
            a, b = low["pos"], low["pos"] + low["len"]
            ov = min(b, e) - max(a, s)
            if ov <= 1 or \
                    (a < s < b <= e and low["fout"] >= ov * .9 and top["fin"] >= ov * .9) or \
                    (s < a < e <= b and top["fout"] >= ov * .9 and low["fin"] >= ov * .9):
                kept.append(low)
                continue
            cut += 1
            if a < s:
                kept.append(dict(low, len=s - a, fout=0))
            if b > e:
                kept.append(dict(low, pos=e, off=low["off"] + e - a, len=b - e, fin=0))
        kept.append(top)
        done = kept
    return sorted(done, key=lambda i: i["pos"]), cut


class Converter:
    def __init__(self, path):
        self.path = os.path.abspath(path)
        self.dir = os.path.dirname(self.path)
        self.m = Model(self.path)
        self.cut = 0
        self.index = {}
        for base, _, names in os.walk(self.dir):
            for name in names:
                key = nfc(name)
                if key not in self.index or os.path.basename(base) == "Audio Files":
                    self.index[key] = os.path.join(base, name)

    def audio(self, wav):
        name = self.m.files[wav][0]
        return name, self.index.get(nfc(name))

    def lane(self, playlist):
        items, cut = resolve_overlaps(self.m.render(playlist))
        self.cut += cut
        return items

    def tracks(self):
        """REAPER tracks. A stereo track whose two sides play the same stereo files in
        the same places becomes one track, otherwise two hard panned ones."""
        out = []
        for name, playlists in self.m.tracks:
            lanes = [self.lane(p) for p in playlists]
            stereo = set()
            for items in lanes:
                for it in items:
                    path = self.audio(it["wav"])[1]
                    stereo.add(bool(path) and channels_of(path) == 2)
            same = len(lanes) == 2 and [self.key(i) for i in lanes[0]] == [self.key(i) for i in lanes[1]]
            if len(lanes) == 1 or (same and stereo <= {True}):
                out.append({"name": name, "pan": 0.0, "items": lanes[0]})
                continue
            for n, items in enumerate(lanes):
                side = ("L", "R")[n] if len(lanes) == 2 else str(n + 1)
                pan = (-1.0, 1.0)[n] if len(lanes) == 2 else 0.0
                for it in items:
                    path = self.audio(it["wav"])[1]
                    if path and channels_of(path) == 2 and n < 2:
                        it["chanmode"] = 3 + n
                out.append({"name": "%s %s" % (name, side), "pan": pan, "items": items})
        return out

    @staticmethod
    def key(i):
        return i["pos"], i["len"], i["off"], i["wav"], i["flag"], i["fin"], i["fout"]


def q(text):
    text = (text or "").replace("\r", " ").replace("\n", " ")
    for mark in ('"', "'", "`"):
        if mark not in text:
            return mark + text + mark
    return '"' + text.replace('"', "'") + '"'


def write_rpp(c, out_path):
    m, rate = c.m, float(c.m.rate)
    tempo = m.tempo()
    tracks = c.tracks()
    out_dir = os.path.dirname(os.path.abspath(out_path))
    L = ['<REAPER_PROJECT 0.1 "7.0" 0', "  SAMPLERATE %d 1 0" % m.rate,
         "  TEMPO %.6f 4 4" % tempo[0][1]]
    if len(tempo) > 1:
        L += ["  <TEMPOENVEX", "    ACT 1 -1"]
        L += ["    PT %.12f %.10f 1" % (m.seconds(beat, tempo), bpm) for beat, bpm in tempo]
        L.append("  >")
    markers = m.markers()
    for n, (pos, name) in enumerate(markers, 1):
        L.append("  MARKER %d %.9f %s 0" % (n, pos, q(name)))
    starts = [i["pos"] for t in tracks for i in t["items"]]
    if starts:
        L.append("  CURSOR %.6f" % (min(starts) / rate))
    for t in tracks:
        L += ["  <TRACK", "    NAME " + q(t["name"]), "    VOLPAN 1 %.6f -1 -1 1" % t["pan"]]
        for it in t["items"]:
            name, path = c.audio(it["wav"])
            path = path or os.path.join(c.dir, "Audio Files", name)
            rel = os.path.relpath(path, out_dir)
            L += ["    <ITEM", "      POSITION %.10f" % (it["pos"] / rate), "      LENGTH %.10f" % (it["len"] / rate),
                  "      LOOP 0", "      NAME " + q(it["name"] + (" [флаг]" if it["flag"] else "")),
                  "      FADEIN %d %.10f 0 %d 0 0 0" % (it["finshape"], it["fin"] / rate, it["finshape"]),
                  "      FADEOUT %d %.10f 0 %d 0 0 0" % (it["foutshape"], it["fout"] / rate, it["foutshape"]),
                  "      SOFFS %.10f" % (it["off"] / rate)]
            if "chanmode" in it:
                L.append("      CHANMODE %d" % it["chanmode"])
            L += ["      <SOURCE WAVE", "        FILE " + q(path if rel.startswith("..") else rel), "      >", "    >"]
        L.append("  >")
    L.append(">")
    with open(out_path, "w", encoding="utf-8") as fh:
        fh.write("\n".join(L) + "\n")
    return tracks, tempo, markers


def clock(seconds):
    return "%d:%02d" % divmod(int(seconds), 60)


def report(c, out_path, tracks, tempo, markers):
    m = c.m
    items = [i for t in tracks for i in t["items"]]
    used = {c.audio(i["wav"]) for i in items}
    missing = sorted(n for n, p in used if not p)
    R = ["Источник: " + c.path, "Результат: " + out_path,
         "Частота %d Гц; темп %s; маркеров: %d"
         % (m.rate, ", затем ".join("%g" % b for _, b in tempo), len(markers)),
         "Дорожек Pro Tools: %d, дорожек в REAPER: %d; аудиоайтемов: %d" % (len(m.tracks), len(tracks), len(items)),
         "Используется аудиофайлов: %d; не найдено: %d" % (len(used), len(missing)),
         "Наложений внутри плейлиста обрезано: %d" % c.cut]
    R += ["  НЕ НАЙДЕН: " + n for n in missing]
    flagged = [(t["name"], sum(i["flag"] for i in t["items"])) for t in tracks]
    flagged = [f for f in flagged if f[1]]
    if flagged:
        R.append('Клипы с неразгаданным признаком (возможно, мьют клипа; оставлены звучащими, в имени "[флаг]"):')
        R.append("  " + ", ".join("%s: %d" % f for f in flagged))
    if m.warn:
        R.append("Предупреждения:")
        R += ["  %s: %d" % kv for kv in m.warn.items()]
    R += ["", "Не переносится: фейдеры, панорама монодорожек, мьюты и соло, плагины, посылы,",
          "автоматизация, MIDI. Размер принят 4/4. Форма фейдов приближённая.", "",
          "Дорожки (айтемов; диапазон на таймлайне):"]
    for t in tracks:
        span = ""
        if t["items"]:
            span = "; %s - %s" % (clock(min(i["pos"] for i in t["items"]) / m.rate),
                                  clock(max(i["pos"] + i["len"] for i in t["items"]) / m.rate))
        R.append("%s | %d%s" % (t["name"], len(t["items"]), span))
    if m.other_tracks:
        R += ["", "Не аудиодорожки (не перенесены): " + ", ".join(m.other_tracks)]
    if m.alternates:
        R += ["", "Неактивные плейлисты (не перенесены):", "  " + ", ".join(m.alternates)]
    return "\n".join(R) + "\n"


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("session")
    ap.add_argument("-o", "--output")
    ap.add_argument("--no-overwrite", action="store_true")
    a = ap.parse_args()
    stem, ext = os.path.splitext(os.path.abspath(a.session))
    out = a.output or "%s (from %s).rpp" % (stem, ext[1:].lower())
    if a.no_overwrite and os.path.exists(out):
        print(out)
        return
    c = Converter(a.session)
    text = report(c, out, *write_rpp(c, out))
    with open(os.path.splitext(out)[0] + " - report.txt", "w", encoding="utf-8") as fh:
        fh.write(text)
    sys.stdout.write(text)


if __name__ == "__main__":
    main()

#!/usr/bin/env python3
"""Make text safe to show in a terminal (review 2, M-d).

    ... | safe-text.py [--width N]

Everything the two local scripts show that comes from a commit, a tag, a file name, a URL or
release.json goes through this first, so text an agent wrote cannot move the cursor, clear a
line, change the title or colours, or look like something else:
  - every character outside printable ASCII (0x20-0x7E) except the line feed is shown as
    <U+XXXX>: control characters (ESC, CR, BEL, ...), bidi and zero-width characters, and any
    non-ASCII letter (so a look-alike letter in an address is seen as what it is);
  - a byte that is not UTF-8 is shown as <0xNN>;
  - a line longer than --width characters (after the above; default 512, above the longest
    address release.json may hold) is cut, and the cut is marked: [... N more characters cut].
It streams (each chunk is written at once), so a prompt without a line end still shows.
Standard library only; importable as a module (safe()).
"""

import codecs
import os
import sys

WIDTH = 512


def _char(c):
    o = ord(c)
    if c == "\n" or 0x20 <= o <= 0x7E:
        return c
    if 0xDC80 <= o <= 0xDCFF:  # a byte that is not UTF-8 (surrogateescape)
        return f"<0x{o - 0xDC00:02X}>"
    return f"<U+{o:04X}>"


class Filter:
    def __init__(self, width=WIDTH):
        self.width = width
        self.col = 0
        self.cut = 0

    def feed(self, text):
        out = []
        for c in text:
            if c == "\n":
                if self.cut:
                    out.append(f" [... {self.cut} more characters cut]")
                out.append("\n")
                self.col = self.cut = 0
                continue
            s = _char(c)
            if self.cut or self.col + len(s) > self.width:
                self.cut += 1
                continue
            out.append(s)
            self.col += len(s)
        return "".join(out)

    def end(self):
        return f" [... {self.cut} more characters cut]\n" if self.cut else ""


def safe(text, width=WIDTH):
    f = Filter(width)
    return f.feed(text) + f.end()


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    width = WIDTH
    if argv[:1] == ["--width"] and len(argv) == 2 and argv[1].isdigit() and int(argv[1]) > 0:
        width = int(argv[1])
    elif argv:
        print("usage: safe-text.py [--width N]", file=sys.stderr)
        return 2
    f = Filter(width)
    dec = codecs.getincrementaldecoder("utf-8")(errors="surrogateescape")
    fd_in, fd_out = sys.stdin.fileno(), sys.stdout.fileno()
    while True:
        chunk = os.read(fd_in, 4096)
        text = dec.decode(chunk, final=not chunk) if chunk else dec.decode(b"", final=True)
        text = f.feed(text) + ("" if chunk else f.end())
        if text:
            data = text.encode("ascii")
            while data:
                data = data[os.write(fd_out, data):]
        if not chunk:
            return 0


if __name__ == "__main__":
    sys.exit(main())

"""Generate original, font-free PNG art for the three LINE postback buttons."""

import argparse
import struct
import zlib
from pathlib import Path

WIDTH, HEIGHT = 2500, 843


def render():
    rows = []
    for y in range(HEIGHT):
        pixels = bytearray()
        for x in range(WIDTH):
            if y < 605:
                left = x < 1250
                color = (12, 93, 78) if left else (28, 60, 117)
                dx, dy = x % 1250 - 625, y - 302
                # An original door-and-arrow pictogram, mirrored for exit.
                if not left:
                    dx = -dx
                door = (-15 <= dx <= 160 and abs(dy) <= 132 and
                        (dx >= 132 or abs(dy) >= 106))
                arrow = (-187 <= dx <= 67 and abs(dy) <= 18 or
                         -7 <= dx <= 84 and abs(abs(dy) - (84 - dx)) < 15)
                white = door or arrow
            else:
                color = (18, 43, 50)
                dx, dy = x - 1250, y - 724
                white = (65**2 <= dx*dx + dy*dy <= 83**2
                         or abs(dx) <= 8 and -45 <= dy <= 7
                         or abs(dy) <= 8 and 0 <= dx <= 40)
            pixels.extend((255, 255, 255) if white else color)
        rows.append(b"\0" + pixels)

    def chunk(kind, payload):
        return (struct.pack("!I", len(payload)) + kind + payload
                + struct.pack("!I", zlib.crc32(kind + payload)))

    return (b"\x89PNG\r\n\x1a\n"
            + chunk(b"IHDR", struct.pack("!IIBBBBB", WIDTH, HEIGHT, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(b"".join(rows), 9)) + chunk(b"IEND", b""))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    with args.output.open("xb") as output:
        output.write(render())

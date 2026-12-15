"""Draw the app icon (a white % sign on a blue square with a red corner tag) as PNGs, standard library only."""
import struct, zlib, math
from pathlib import Path

OUT = Path(__file__).resolve().parent.parent / "web" / "icons"
NAVY, WHITE, RED = (0, 32, 91), (255, 255, 255), (228, 0, 43)

def pixel(x, y, n):
    u, v = x / n, y / n
    # red tag in the top-right corner
    if u + (1 - v) > 1.62:
        return RED
    # % sign: two rings and a diagonal bar, centred
    for cx, cy in ((0.36, 0.36), (0.64, 0.64)):
        d = math.hypot(u - cx, v - cy)
        if 0.055 <= d <= 0.115:
            return WHITE
    # bar from bottom-left to top-right
    dist = abs((u - 0.5) + (v - 0.5)) / math.sqrt(2)
    if dist < 0.035 and 0.22 < u < 0.78:
        return WHITE
    return NAVY

def png(n, path):
    ss = 3  # supersampling for smooth edges
    rows = []
    for y in range(n):
        row = bytearray([0])
        for x in range(n):
            acc = [0, 0, 0]
            for sy in range(ss):
                for sx in range(ss):
                    c = pixel((x + (sx + .5) / ss) * 1.0, (y + (sy + .5) / ss) * 1.0, n)
                    for i in range(3): acc[i] += c[i]
            row += bytes(a // (ss * ss) for a in acc)
        rows.append(bytes(row))
    raw = zlib.compress(b"".join(rows), 9)
    def chunk(t, d): return struct.pack(">I", len(d)) + t + d + struct.pack(">I", zlib.crc32(t + d) & 0xffffffff)
    data = b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", n, n, 8, 2, 0, 0, 0)) + chunk(b"IDAT", raw) + chunk(b"IEND", b"")
    path.write_bytes(data)

OUT.mkdir(parents=True, exist_ok=True)
for n in (180, 192, 512):
    png(n, OUT / f"icon-{n}.png")
    print("wrote", OUT / f"icon-{n}.png")

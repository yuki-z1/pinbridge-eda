"""Draw the original PinBridge chip and suspension bridge in SVG and 4×4 SSAA PNG."""

import argparse
import math
import struct
import zlib
from pathlib import Path


SSAA = 4
VIEW = 128


def chunk(kind, data):
    return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))


class Canvas:
    """Share the 128-unit drawing and gradient stops between both renderers."""

    def __init__(self, size):
        self.size = size
        self.side = size * SSAA
        self.scale = self.side / VIEW
        self.pixels = bytearray(self.side * self.side * 4)
        self.svg = [f'<svg xmlns="http://www.w3.org/2000/svg" width="{size}" height="{size}" '
                    f'viewBox="0 0 {VIEW} {VIEW}">', '<defs>']
        self.paints = {}

    def gradient(self, name, axis, start, end, *stops):
        x1, y1, x2, y2 = (start, 0, end, 0) if axis == "x" else (0, start, 0, end)
        self.svg.append(f'<linearGradient id="{name}" gradientUnits="userSpaceOnUse" '
                        f'x1="{x1}" y1="{y1}" x2="{x2}" y2="{y2}">')
        for t, color in stops:
            self.svg.append(f'<stop offset="{t}" stop-color="{color}"/>')
        self.svg.append('</linearGradient>')

        palette = []
        for i in range(self.side):
            t = min(1, max(0, ((i + 0.5) / self.scale - start) / (end - start)))
            for (a, left), (b, right) in zip(stops, stops[1:]):
                if t <= b:
                    f = (t - a) / (b - a)
                    rgb = zip(bytes.fromhex(left[1:]), bytes.fromhex(right[1:]))
                    palette.append(bytes(round(lo + (hi - lo) * f) for lo, hi in rgb) + b"\xff")
                    break
        self.paints[name] = (axis, palette)

    def paint(self, color):
        if color.startswith("#"):
            self.paints.setdefault(color, ("solid", bytes.fromhex(color[1:]) + b"\xff"))
            return color
        return f"url(#{color})"

    def index(self, coord):
        return max(0, min(self.side, math.ceil(coord * self.scale - 0.5)))

    def span(self, y, left, right, color, opacity=1):
        x0, x1 = self.index(left), self.index(right)
        if x1 <= x0:
            return
        axis, palette = self.paints[color]
        if axis == "x":
            row = b"".join(palette[x0:x1])
        else:
            rgba = palette[y] if axis == "y" else palette
            row = rgba * (x1 - x0)
        p = (y * self.side + x0) * 4
        if opacity < 1:  # Halos only overlay the opaque card.
            row = bytes(round(a + (b - a) * opacity)
                        for a, b in zip(self.pixels[p:p + len(row)], row))
        self.pixels[p:p + len(row)] = row

    def rect(self, x, y, w, h, radius, color, opacity=1):
        fill = self.paint(color)
        alpha = f' opacity="{opacity:g}"' if opacity != 1 else ""
        if w == h == 2 * radius:
            shape = f'circle cx="{x + radius:g}" cy="{y + radius:g}" r="{radius:g}"'
        else:
            shape = f'rect x="{x:g}" y="{y:g}" width="{w:g}" height="{h:g}" rx="{radius:g}"'
        self.svg.append(f'<{shape} fill="{fill}"{alpha}/>')
        for row in range(self.index(y), self.index(y + h)):
            dy = max(0, abs((row + 0.5) / self.scale - y - h / 2) - (h / 2 - radius))
            inset = radius - math.sqrt(max(0, radius * radius - dy * dy))
            self.span(row, x + inset, x + w - inset, color, opacity)

    def dot(self, x, y, r, color, opacity=1):
        self.rect(x - r, y - r, 2 * r, 2 * r, r, color, opacity)

    def cable(self, start, control, end, width, color):
        points = f"{start[0]} {start[1]} Q{control[0]} {control[1]} {end[0]} {end[1]}"
        self.svg.append(f'<path d="M{points}" fill="none" stroke="{self.paint(color)}" '
                        f'stroke-width="{width}" stroke-linecap="round"/>')
        # Approximate a quadratic by short round-ended segments, sampling only their bounds.
        x, y = start
        r = width / 2
        for k in range(1, 49):
            t = k / 48
            u, v = ((1 - t)**2 * a + 2 * t * (1 - t) * b + t*t * c
                    for a, b, c in zip(start, control, end))
            dx, dy = u - x, v - y
            for j in range(self.index(min(y, v) - r), self.index(max(y, v) + r)):
                py = (j + 0.5) / self.scale - y
                left = right = None
                for i in range(self.index(x - r), self.index(u + r)):
                    px = (i + 0.5) / self.scale - x
                    f = min(1, max(0, (px*dx + py*dy) / (dx*dx + dy*dy)))
                    if (px - f*dx)**2 + (py - f*dy)**2 <= r*r:
                        if left is None:
                            left = i
                        right = i + 1
                if left is not None:
                    self.span(j, left / self.scale, right / self.scale, color)
            x, y = u, v

    def png(self):
        # Average premultiplied RGB at the transparent corners, then store straight RGBA.
        data = bytearray()
        pixels = self.pixels
        stride = self.side * 4
        for y in range(0, self.side, SSAA):
            data.append(0)  # No PNG filter.
            for x in range(0, self.side, SSAA):
                p = y * stride + x * 4
                block = b"".join(pixels[i:i + SSAA * 4] for i in range(p, p + SSAA * stride, stride))
                count = block[3::4].count(255)
                data.extend(round(sum(block[c::4]) / (count or 1)) for c in range(3))
                data.append(round(255 * count / SSAA**2))
        header = struct.pack(">IIBBBBB", self.size, self.size, 8, 6, 0, 0, 0)
        return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header)
                + chunk(b"IDAT", zlib.compress(data, 9)) + chunk(b"IEND", b""))


def draw(size):
    c = Canvas(size)
    c.gradient("sea", "y", 0, 128, (0, "#0b1623"), (1, "#13263a"))
    c.gradient("rim", "y", 30, 98, (0, "#68859f"), (0.45, "#304b63"), (1, "#3c5b78"))
    c.gradient("chip", "y", 32, 96, (0, "#20384e"), (1, "#081423"))
    c.gradient("trace", "x", 15, 113, (0, "#63ebc2"), (1, "#58b9ff"))
    metal = ((0, "#60859f"), (0.26, "#d6f0f8"), (0.58, "#91b4cd"), (1, "#486580"))
    for name, axis, start, end in (("top", "y", 18, 31), ("bottom", "y", 110, 97),
                                   ("left", "x", 18, 31), ("right", "x", 110, 97)):
        c.gradient(name, axis, start, end, *metal)
    c.svg.append("</defs>")

    c.rect(2, 2, 124, 124, 26, "#28445c")
    c.rect(3.5, 3.5, 121, 121, 24.5, "sea")
    c.rect(28, 30, 72, 72, 10, "#081321")
    for p in range(40, 89, 8):
        c.rect(p - 2.25, 18, 4.5, 14, 1.4, "top")
        c.rect(p - 2.25, 96, 4.5, 14, 1.4, "bottom")
        c.rect(18, p - 2.25, 14, 4.5, 1.4, "left")
        c.rect(96, p - 2.25, 14, 4.5, 1.4, "right")
    c.rect(29, 29, 70, 70, 8, "#060f1c")
    c.rect(30, 30, 68, 68, 7, "rim")
    c.rect(31.5, 31.5, 65, 65, 5.5, "chip")
    c.dot(39.5, 39.5, 3.25, "#0a1728")
    c.dot(39.5, 39.5, 2.15, "#c5e4f1")

    pads = [(15, 72, 7), (113, 72, 7), (47, 48, 5), (81, 48, 5)]
    for x, y, radius in pads:
        for extra in range(5, 0, -1):
            c.dot(x, y, radius + extra, "trace", (8 - extra) * 0.012)
    for x, y in [(37, 62), (56, 58), (64, 61), (72, 58), (91, 62)]:
        c.rect(x - 1, y, 2, 72 - y, 1, "trace")
    for start, control, end in [((19, 72), (36, 68), (47, 48)),
                                ((47, 48), (64, 75), (81, 48)),
                                ((81, 48), (92, 68), (109, 72))]:
        c.cable(start, control, end, 3.7, "trace")
    for x in (47, 81):
        c.rect(x - 2.25, 48, 4.5, 37, 2, "trace")
        c.rect(x - 5, 83, 10, 3, 1.5, "trace")
    c.rect(16, 70, 96, 4, 2, "trace")
    for x, y, radius in pads:
        c.dot(x, y, radius, "trace")
        c.dot(x, y, radius * 0.56, "#0b1b2d")
        if radius > 5:
            c.dot(x, y, 1.65, "#dcffff")
    c.svg.append("</svg>")
    return c


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--size", type=int, default=128, help="square edge in pixels (default 128)")
    args = parser.parse_args()
    if args.size < 1:
        parser.error("--size must be positive")
    canvas = draw(args.size)
    folder = Path(__file__).resolve().parent
    (folder / "logo.svg").write_text("\n".join(canvas.svg) + "\n", encoding="utf-8", newline="\n")
    (folder / "logo.png").write_bytes(canvas.png())

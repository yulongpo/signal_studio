#!/usr/bin/env python3
"""Render the standalone FFSCN converter icon.

The artwork is drawn from the same 512x512 geometry for every output size.
Small sizes use a simplified composition (fewer bars, no grid, no chip pins)
so the silhouette stays readable in the taskbar and the title bar. Every
size is drawn at 4x and downsampled with Lanczos instead of resizing one
master bitmap, which keeps strokes crisp at 16 px.
"""
from __future__ import annotations

import hashlib
import struct
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "tools" / "ffscn_converter" / "resources"
PNG = OUT / "png"

FRAME_TOP = (23, 228, 234, 255)
FRAME_BOTTOM = (17, 96, 246, 255)
INTERIOR_TOP = (14, 51, 87, 255)
INTERIOR_BOTTOM = (3, 11, 24, 255)
CHIP_FILL = (5, 20, 38, 235)
CHIP_STROKE = (52, 231, 255, 255)
BAR_TOP = (34, 240, 232, 255)
BAR_BOTTOM = (10, 100, 216, 255)
ARROW_TOP = (255, 255, 255, 255)
ARROW_BOTTOM = (126, 233, 255, 255)

SIZES = (16, 24, 32, 48, 64, 128, 256, 512)
ICO_SIZES = (16, 24, 32, 48, 64, 128, 256)
SCALE = 4


def _gradient(width: int, height: int, top, bottom) -> Image.Image:
    t = np.linspace(0.0, 1.0, height, dtype=np.float32)[:, None, None]
    a = np.array(top, dtype=np.float32)
    b = np.array(bottom, dtype=np.float32)
    rows = np.clip(a * (1.0 - t) + b * t, 0, 255).astype(np.uint8)
    return Image.fromarray(np.repeat(rows, width, axis=1), "RGBA")


def _mask(size: int, shapes) -> Image.Image:
    mask = Image.new("L", (size, size), 0)
    draw = ImageDraw.Draw(mask)
    for shape in shapes:
        kind, box, radius = shape
        if kind == "round":
            draw.rounded_rectangle(box, radius, fill=255)
        elif kind == "poly":
            draw.polygon(box, fill=255)
    return mask


def draw_icon(target: int) -> Image.Image:
    px = target * SCALE
    k = px / 512.0
    small = target <= 32
    tiny = target <= 24
    image = Image.new("RGBA", (px, px), (0, 0, 0, 0))

    def box(l, t, r, b):
        return (l * k, t * k, r * k, b * k)

    frame = _mask(px, [("round", box(14, 14, 498, 498), 116 * k)])
    image.paste(_gradient(px, px, FRAME_TOP, FRAME_BOTTOM), (0, 0), frame)
    body = _mask(px, [("round", box(34, 34, 478, 478), 100 * k)])
    image.paste(_gradient(px, px, INTERIOR_TOP, INTERIOR_BOTTOM), (0, 0), body)

    clip = _mask(px, [("round", box(46, 46, 466, 466), 88 * k)])
    if not small:
        grid = Image.new("RGBA", (px, px), (0, 0, 0, 0))
        grid_draw = ImageDraw.Draw(grid)
        step = 62 * k
        for x in np.arange(46 * k, 466 * k + step, step):
            grid_draw.line((x, 46 * k, x, 466 * k), fill=(90, 166, 218, 36), width=max(1, int(2 * k)))
        for y in np.arange(46 * k, 466 * k + step, step):
            grid_draw.line((46 * k, y, 466 * k, y), fill=(90, 166, 218, 36), width=max(1, int(2 * k)))
        image.paste(grid, (0, 0), clip)

    heights = (44, 70, 104, 150, 112, 76, 48) if not small else (58, 96, 132, 84)
    widths = 18 if not small else 24
    gap = 14 if not small else 22
    total = len(heights) * widths + (len(heights) - 1) * gap
    left = 88 if not small else 82
    left = min(left, 256 - total / 2)
    baseline = 408 if not small else 416
    bar_shapes = []
    for index, height in enumerate(heights):
        x = left + index * (widths + gap)
        bar_shapes.append(("round", (x * k, (baseline - height) * k, (x + widths) * k, baseline * k), 7 * k))
    bars_mask = _mask(px, bar_shapes)
    image.paste(_gradient(px, px, BAR_TOP, BAR_BOTTOM), (0, 0), bars_mask)

    if not tiny:
        chip_box = box(344, 168, 452, 344)
        chip_radius = 30 * k
        chip_width = max(2, int((14 if not small else 20) * k))
        ImageDraw.Draw(image).rounded_rectangle(
            chip_box, chip_radius, fill=CHIP_FILL,
            outline=CHIP_STROKE, width=chip_width)
        if not small:
            for y in (206, 256, 306):
                ImageDraw.Draw(image).rounded_rectangle(
                    (452 * k, (y - 5) * k, 474 * k, (y + 5) * k), 5 * k, fill=CHIP_STROKE)

    arrow_mask = _mask(px, [("round", box(230, 230, 306, 282), 16 * k),
                            ("poly", [(296 * k, 178 * k), (378 * k, 256 * k), (296 * k, 334 * k)], 0)])
    if tiny:
        arrow_mask = _mask(px, [("round", box(236, 238, 300, 274), 10 * k),
                                ("poly", [(296 * k, 196 * k), (366 * k, 256 * k), (296 * k, 316 * k)], 0)])
    image.paste(_gradient(px, px, ARROW_TOP, ARROW_BOTTOM), (0, 0), arrow_mask)

    return image.resize((target, target), Image.LANCZOS)


def _write_ico(path: Path, images: dict[int, Image.Image]) -> None:
    entries = []
    offset = 6 + 16 * len(images)
    for size in sorted(images):
        raw = path.parent / f".ico-{size}.png"
        images[size].save(raw, format="PNG")
        data = raw.read_bytes()
        raw.unlink()
        width = 0 if size >= 256 else size
        height = width
        entries.append((width, height, data, offset))
        offset += len(data)
    with path.open("wb") as handle:
        handle.write(struct.pack("<HHH", 0, 1, len(entries)))
        for width, height, data, data_offset in entries:
            handle.write(struct.pack("<BBBBHHII", width, height, 0, 0, 1, 32, len(data), data_offset))
        for _width, _height, data, _offset in entries:
            handle.write(data)


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    PNG.mkdir(parents=True, exist_ok=True)
    rendered = {size: draw_icon(size) for size in SIZES}
    for size, image in rendered.items():
        path = PNG / f"ffscn_converter_icon_{size}.png"
        image.save(path, format="PNG", optimize=True)
        print(f"{path.relative_to(ROOT)}\t{path.stat().st_size}\t{hashlib.sha256(path.read_bytes()).hexdigest()}")
    ico = OUT / "ffscn_converter.ico"
    _write_ico(ico, {size: rendered[size] for size in ICO_SIZES})
    print(f"{ico.relative_to(ROOT)}\t{ico.stat().st_size}\t{hashlib.sha256(ico.read_bytes()).hexdigest()}")


if __name__ == "__main__":
    main()

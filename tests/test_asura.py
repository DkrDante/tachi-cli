import io

from PIL import Image

from tachi.sources.asura import _unwrap, descramble


def test_unwrap_astro_props():
    raw = {"chapters": [1, [[0, {"number": [0, 3], "title": [0, "x"]}], [0, {"number": [0, 2], "title": [0, None]}]]]}
    assert _unwrap(raw) == {"chapters": [{"number": 3, "title": "x"}, {"number": 2, "title": None}]}


def test_descramble_restores_tile_order():
    cols, rows, size = 2, 2, 10
    colors = [(255, 0, 0), (0, 255, 0), (0, 0, 255), (255, 255, 0)]
    # served image: tile w belongs at position tiles[w]
    tiles = [1, 2, 3, 0]  # not its own inverse, so the direction is checked
    served = Image.new("RGB", (cols * size, rows * size))
    for w, dest in enumerate(tiles):
        served.paste(colors[dest], ((w % cols) * size, (w // cols) * size, (w % cols + 1) * size, (w // cols + 1) * size))
    buf = io.BytesIO()
    served.save(buf, "PNG")

    out = Image.open(io.BytesIO(descramble(buf.getvalue(), tiles, cols, rows))).convert("RGB")
    for pos, color in enumerate(colors):
        x, y = (pos % cols) * size + size // 2, (pos // cols) * size + size // 2
        got = out.getpixel((x, y))
        assert all(abs(a - b) <= 8 for a, b in zip(got, color)), (pos, got, color)  # webp is lossy

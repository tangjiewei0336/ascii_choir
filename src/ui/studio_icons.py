"""编辑器工具栏图标。使用 24 单位画布，按目标像素尺寸四倍采样。"""

from math import cos, pi, sin

from PIL import Image, ImageDraw, ImageTk


def _draw_icon(name: str, size: int, color: str) -> Image.Image:
    if size < 1:
        raise ValueError("Icon size must be positive")
    side = size * 4
    scale = side / 24
    stroke = max(1, round(1.9 * scale))
    image = Image.new("RGBA", (side, side))
    pen = ImageDraw.Draw(image)

    def coords(*values):
        return tuple(round(v * scale - 0.5) for v in values)

    def line(*points):
        path = [coords(*p) for p in points]
        pen.line(path, color, stroke, joint="curve")
        # 圆头保持短笔画清晰，例如播放区间的端点。
        for x, y in (path[0], path[-1]):
            r = stroke // 2
            pen.ellipse((x - r, y - r, x - r + stroke - 1, y - r + stroke - 1), color)

    def solid(*points):
        pen.polygon([coords(*p) for p in points], color)

    if name == "logo":
        for x, top, bottom in ((3, 10, 14), (7.5, 6, 17), (12, 2, 22),
                               (16.5, 8, 19), (21, 10, 14)):
            pen.rounded_rectangle(coords(x - 1.45, top, x + 1.45, bottom),
                                  radius=1.45 * scale, fill=color)
    elif name == "folder":
        line((3, 5), (9, 5), (11.5, 7.5), (20, 7.5), (21.5, 9),
             (21.5, 18.5), (20, 20), (4, 20), (2.5, 18.5), (2.5, 6), (3, 5))
        line((3, 10.5), (21, 10.5))
    elif name == "play":
        solid((6, 3), (21, 12), (6, 21))
    elif name == "segment":
        line((5, 4), (2.5, 4), (2.5, 20), (5, 20))
        line((19, 4), (21.5, 4), (21.5, 20), (19, 20))
        solid((8, 6), (17.5, 12), (8, 18))
    elif name == "stop":
        pen.rounded_rectangle(coords(4, 4, 20, 20), radius=2 * scale, fill=color)
    elif name == "mic":
        pen.rounded_rectangle(coords(8.5, 2, 15.5, 14), radius=3.5 * scale,
                              outline=color, width=stroke)
        pen.arc(coords(4, 2, 20, 18), 0, 180, fill=color, width=stroke)
        line((12, 17), (12, 21.5))
        line((8.5, 21.5), (15.5, 21.5))
    elif name == "piano":
        pen.rounded_rectangle(coords(1.5, 4, 22.5, 20), radius=2 * scale,
                              outline=color, width=stroke)
        for x in (9, 15):
            pen.rectangle(coords(x - 1.6, 5, x + 1.6, 13), color)
            line((x, 13), (x, 19))
    elif name == "drums":
        line((3, 3), (10, 8.5))
        line((21, 3), (14, 8.5))
        pen.ellipse(coords(2, 7, 22, 14), outline=color, width=stroke)
        line((3, 11), (3, 18))
        line((21, 11), (21, 18))
        pen.arc(coords(2, 14, 22, 21.5), 0, 180, fill=color, width=stroke)
        line((9, 13.5), (9, 20))
        line((15, 13.5), (15, 20))
    elif name == "help":
        pen.ellipse(coords(1.5, 1.5, 22.5, 22.5), outline=color, width=stroke)
        pen.arc(coords(8.5, 6, 15.5, 12.5), 180, 400, fill=color, width=stroke)
        line((14, 10.8), (12, 12.5), (12, 13.5))
        pen.ellipse(coords(10.8, 15.5, 13.2, 17.9), color)
    elif name == "file":
        line((5, 3), (13, 3), (19, 9), (19, 21), (5, 21), (5, 3))
        line((13, 3), (13, 9), (19, 9))
        line((8.5, 13), (15.5, 13))
        line((8.5, 17), (13.5, 17))
    elif name in ("eye", "eye_off"):
        line((2, 12), (4, 9), (8, 6.5), (12, 5.7), (16, 6.5), (20, 9),
             (22, 12), (20, 15), (16, 17.5), (12, 18.3), (8, 17.5), (4, 15), (2, 12))
        pen.ellipse(coords(9, 9, 15, 15), fill=color)
        if name == "eye_off":
            pen.line((coords(3, 3), coords(21, 21)), (0, 0, 0, 0), 3 * stroke)
            line((3, 3), (21, 21))
    elif name == "preview":
        solid((8, 6), (20, 3), (20, 7), (8, 10))
        for x, y in ((9, 18.5), (19, 16)):
            line((x, y - 11), (x, y))
            pen.ellipse(coords(x - 6, y - 3, x + 1, y + 3), color)
    elif name in ("minus", "plus"):
        line((5, 12), (19, 12))
        if name == "plus":
            line((12, 5), (12, 19))
    elif name == "settings":
        teeth = []
        for i in range(6):
            for angle, radius in ((-30, 8), (-16, 8), (-10, 10.5),
                                  (10, 10.5), (16, 8)):
                a = (i * 60 + angle) * pi / 180
                teeth.append((12 + radius * cos(a), 12 + radius * sin(a)))
        line(*teeth, teeth[0])
        pen.ellipse(coords(8, 8, 16, 16), outline=color, width=stroke)
    else:
        raise ValueError(f"Unknown studio icon: {name}")

    return image.resize((size, size), getattr(Image, "Resampling", Image).LANCZOS)


def icon(master, name: str, size: int, color: str) -> ImageTk.PhotoImage:
    """返回指定像素大小的透明图标，调用方需持有引用。"""
    return ImageTk.PhotoImage(_draw_icon(name, size, color), master=master)

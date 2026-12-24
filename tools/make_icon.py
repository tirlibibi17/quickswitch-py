"""Draw an original folder + lightning bolt icon and save it as a multi-size .ico."""
import sys
from PIL import Image, ImageDraw, ImageFilter

S = 1024  # draw large, then downsample


def rr(d, box, r, fill):
    d.rounded_rectangle(box, radius=r, fill=fill)


def draw():
    img = Image.new("RGBA", (S, S), (0, 0, 0, 0))

    # Soft shadow
    sh = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    sd = ImageDraw.Draw(sh)
    rr(sd, (70, 250, 960, 900), 70, (0, 0, 0, 90))
    sh = sh.filter(ImageFilter.GaussianBlur(28))
    img.alpha_composite(sh, (0, 18))

    d = ImageDraw.Draw(img)
    # Back of the folder with its tab
    back = (214, 146, 32, 255)
    rr(d, (60, 170, 430, 330), 50, back)                 # tab
    d.polygon([(380, 170), (500, 270), (380, 270)], fill=back)  # tab slope
    rr(d, (60, 240, 964, 860), 60, back)                 # back panel

    # Sheet of paper peeking out
    rr(d, (130, 290, 894, 560), 28, (250, 250, 245, 255))

    # Front panel with a vertical gradient
    front = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    grad = Image.new("RGBA", (1, S))
    top, bot = (255, 214, 92), (246, 176, 46)
    for y in range(S):
        t = min(max((y - 360) / 520, 0), 1)
        grad.putpixel((0, y), tuple(int(top[i] + (bot[i] - top[i]) * t) for i in range(3)) + (255,))
    grad = grad.resize((S, S))
    mask = Image.new("L", (S, S), 0)
    ImageDraw.Draw(mask).rounded_rectangle((60, 360, 964, 880), radius=60, fill=255)
    front.paste(grad, (0, 0), mask)
    img.alpha_composite(front)
    # Highlight along the top edge of the front panel
    d.rounded_rectangle((90, 372, 934, 392), radius=10, fill=(255, 236, 160, 255))

    # Lightning bolt (bottom right), white outline for contrast
    bolt = [(700, 300), (470, 680), (630, 680), (540, 1000), (900, 560), (720, 560), (840, 300)]
    outline = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    od = ImageDraw.Draw(outline)
    od.polygon(bolt, fill=(255, 255, 255, 255))
    outline = outline.filter(ImageFilter.MaxFilter(61))
    img.alpha_composite(outline)
    d = ImageDraw.Draw(img)
    d.polygon(bolt, fill=(24, 110, 230, 255))
    # Lighter left facet for a bit of depth
    d.polygon([(700, 300), (470, 680), (630, 680), (760, 300)], fill=(60, 150, 255, 255))
    return img


if __name__ == "__main__":
    out = sys.argv[1]
    big = draw()
    sizes = [(16, 16), (20, 20), (24, 24), (32, 32), (40, 40), (48, 48), (64, 64), (256, 256)]
    big.resize((256, 256), Image.LANCZOS).save(out, format="ICO", sizes=sizes)
    big.resize((256, 256), Image.LANCZOS).save(out.replace(".ico", "_preview.png"))
    # Preview of small sizes side by side
    strip = Image.new("RGBA", (16 + 24 + 32 + 48 + 64 + 6 * 10, 74), (255, 255, 255, 255))
    x = 10
    for s in (16, 24, 32, 48, 64):
        strip.alpha_composite(big.resize((s, s), Image.LANCZOS), (x, 5))
        x += s + 10
    strip.save(out.replace(".ico", "_small.png"))

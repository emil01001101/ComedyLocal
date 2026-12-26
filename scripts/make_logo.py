"""Draws assets/logo.png, the default ComedyLocal logo (an original design).

    python scripts/make_logo.py [output.png]
"""

import sys
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

ROOT = Path(__file__).resolve().parent.parent
FONT = ROOT / "comedylocal" / "fonts" / "DejaVuSans-Bold.ttf"
SCALE = 4                       # drawn larger, then reduced: smooth edges
NIGHT, AMBER, WHITE = (24, 22, 48, 235), (255, 190, 46, 255), (255, 255, 255, 255)


def main(target: Path) -> None:
    height, pad = 200 * SCALE, 30 * SCALE
    font = ImageFont.truetype(str(FONT), 84 * SCALE)
    first, second = font.getlength("Comedy"), font.getlength("Local")
    face = height - 2 * pad
    width = round(pad + face + pad * 0.8 + first + second + pad * 1.3)
    logo = Image.new("RGBA", (width, height), (255, 255, 255, 0))
    draw = ImageDraw.Draw(logo)

    # A dark plate with a light rim is readable on any scene.
    draw.rounded_rectangle(
        (0, 0, width - 1, height - 1), 52 * SCALE, fill=NIGHT, outline=(255, 255, 255, 215), width=5 * SCALE
    )

    # A laughing television: round screen corners, two antennas, a big smile.
    left, top = pad, pad + 16 * SCALE
    right, bottom = left + face, pad + face
    middle = (left + right) / 2
    for side in (-1, 1):
        tip = (middle + side * 34 * SCALE, pad - 12 * SCALE)
        draw.line((middle, top + 6 * SCALE, *tip), fill=AMBER, width=8 * SCALE)
        draw.ellipse((tip[0] - 8 * SCALE, tip[1] - 8 * SCALE, tip[0] + 8 * SCALE, tip[1] + 8 * SCALE), fill=AMBER)
    draw.rounded_rectangle((left, top, right, bottom), 30 * SCALE, fill=AMBER)
    for side in (-1, 1):
        eye = middle + side * 29 * SCALE
        draw.arc((eye - 15 * SCALE, top + 26 * SCALE, eye + 15 * SCALE, top + 56 * SCALE), 180, 360,
                 fill=NIGHT[:3], width=8 * SCALE)
    draw.chord((middle - 42 * SCALE, top + 26 * SCALE, middle + 42 * SCALE, top + 104 * SCALE), 0, 180,
               fill=NIGHT[:3])

    x = right + pad * 0.8
    draw.text((x, height / 2), "Comedy", font=font, fill=AMBER, anchor="lm")
    draw.text((x + first, height / 2), "Local", font=font, fill=WHITE, anchor="lm")
    target.parent.mkdir(parents=True, exist_ok=True)
    logo.resize((width // SCALE, height // SCALE), Image.Resampling.LANCZOS).save(target, optimize=True)
    print(f"{target}: {width // SCALE}x{height // SCALE}")


if __name__ == "__main__":
    main(Path(sys.argv[1]) if len(sys.argv) > 1 else ROOT / "assets" / "logo.png")

"""Draws assets/logo.png, the default ComedyLocal logo (an original design).

    python scripts/make_logo.py [output.png]
"""

import sys
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

ROOT = Path(__file__).resolve().parent.parent
FONT = ROOT / "comedylocal" / "fonts" / "DejaVuSans-Bold.ttf"
SCALE, WIDTH, HEIGHT = 4, 1000, 200      # drawn larger, then reduced: smooth edges
NIGHT, AMBER, WHITE = (24, 22, 48, 235), (255, 190, 46, 255), (255, 255, 255, 255)


def main(target: Path) -> None:
    logo = Image.new("RGBA", (WIDTH * SCALE, HEIGHT * SCALE), (255, 255, 255, 0))
    draw = ImageDraw.Draw(logo)

    def at(*numbers: float) -> tuple[float, ...]:
        return tuple(number * SCALE for number in numbers)

    # A long dark plate is readable on any scene.
    draw.rounded_rectangle((0, 0, logo.width - 1, logo.height - 1), 40 * SCALE, fill=NIGHT)

    # A laughing television: round screen corners, two antennas, a big smile.
    middle = 112
    for way in (-1, 1):
        tip = middle + way * 30
        draw.line(at(middle, 60, tip, 27), fill=AMBER, width=10 * SCALE)
        draw.ellipse(at(tip - 9, 18, tip + 9, 36), fill=AMBER)
    draw.rounded_rectangle(at(middle - 80, 50, middle + 80, 180), 30 * SCALE, fill=AMBER)
    for way in (-1, 1):
        eye = middle + way * 34
        draw.arc(at(eye - 18, 74, eye + 18, 110), 180, 360, fill=NIGHT[:3], width=10 * SCALE)
    draw.chord(at(middle - 50, 70, middle + 50, 164), 0, 180, fill=NIGHT[:3])

    # Both words fill the rest of the plate.
    left, right = 222, WIDTH - 32
    size = 200
    while ImageFont.truetype(str(FONT), size).getlength("COMEDYLOCAL") > right - left:
        size -= 1
    font = ImageFont.truetype(str(FONT), size * SCALE)
    draw.text(at(left, HEIGHT / 2), "COMEDY", font=font, fill=AMBER, anchor="lm")
    draw.text(at(right, HEIGHT / 2), "LOCAL", font=font, fill=WHITE, anchor="rm")
    target.parent.mkdir(parents=True, exist_ok=True)
    logo.resize((WIDTH, HEIGHT), Image.Resampling.LANCZOS).save(target, optimize=True)
    print(f"{target}: {WIDTH}x{HEIGHT}")


if __name__ == "__main__":
    main(Path(sys.argv[1]) if len(sys.argv) > 1 else ROOT / "assets" / "logo.png")

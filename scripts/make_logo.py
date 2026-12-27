"""Draws assets/logo.png, the default ComedyLocal logo (an original design).

    python scripts/make_logo.py [output.png]
"""

import sys
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

ROOT = Path(__file__).resolve().parent.parent
FONT = ROOT / "comedylocal" / "fonts" / "DejaVuSans-Bold.ttf"
SCALE, SIZE = 4, 480             # drawn larger, then reduced: smooth edges
NIGHT, AMBER, WHITE = (24, 22, 48, 235), (255, 190, 46, 255), (255, 255, 255, 255)


def main(target: Path) -> None:
    side = SIZE * SCALE
    logo = Image.new("RGBA", (side, side), (255, 255, 255, 0))
    draw = ImageDraw.Draw(logo)

    def at(*numbers: float) -> tuple[float, ...]:
        return tuple(number * SCALE for number in numbers)

    # A dark disc with a light rim is readable on any scene.
    draw.ellipse((0, 0, side - 1, side - 1), fill=NIGHT, outline=WHITE, width=14 * SCALE)

    # A laughing television: round screen corners, two antennas, a big smile.
    middle = SIZE / 2
    for way in (-1, 1):
        tip = middle + way * 50
        draw.line(at(middle, 110, tip, 58), fill=AMBER, width=14 * SCALE)
        draw.ellipse(at(tip - 13, 45, tip + 13, 71), fill=AMBER)
    draw.rounded_rectangle(at(middle - 118, 98, middle + 118, 292), 46 * SCALE, fill=AMBER)
    for way in (-1, 1):
        eye = middle + way * 48
        draw.arc(at(eye - 26, 134, eye + 26, 186), 180, 360, fill=NIGHT[:3], width=14 * SCALE)
    draw.chord(at(middle - 72, 126, middle + 72, 264), 0, 180, fill=NIGHT[:3])

    for text, y, size, color in (("COMEDY", 335, 62, AMBER), ("LOCAL", 392, 50, WHITE)):
        font = ImageFont.truetype(str(FONT), size * SCALE)
        draw.text(at(middle, y), text, font=font, fill=color, anchor="mm")
    target.parent.mkdir(parents=True, exist_ok=True)
    logo.resize((SIZE, SIZE), Image.Resampling.LANCZOS).save(target, optimize=True)
    print(f"{target}: {SIZE}x{SIZE}")


if __name__ == "__main__":
    main(Path(sys.argv[1]) if len(sys.argv) > 1 else ROOT / "assets" / "logo.png")

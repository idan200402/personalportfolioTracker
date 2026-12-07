"""Rebuild the small application icon using the project's existing Pillow dependency."""
from pathlib import Path

from PIL import Image, ImageDraw


def main():
    scale = 4
    image = Image.new("RGBA", (256 * scale, 256 * scale), (0, 0, 0, 0))
    draw = ImageDraw.Draw(image)

    def box(bounds):
        return tuple(value * scale for value in bounds)

    draw.rounded_rectangle(box((8, 8, 248, 248)), radius=52 * scale, fill="#0F1722")
    draw.rounded_rectangle(box((48, 156, 76, 202)), radius=6 * scale, fill="#234F52")
    draw.rounded_rectangle(box((96, 128, 124, 202)), radius=6 * scale, fill="#2B766C")
    draw.rounded_rectangle(box((144, 96, 172, 202)), radius=6 * scale, fill="#35A18B")
    points = [(50, 139), (98, 108), (136, 120), (203, 56)]
    draw.line([(x * scale, y * scale) for x, y in points], fill="#82F0D0", width=12 * scale, joint="curve")
    draw.line([(168 * scale, 56 * scale), (203 * scale, 56 * scale), (203 * scale, 91 * scale)], fill="#82F0D0", width=12 * scale, joint="curve")
    icon_path = Path(__file__).resolve().parents[1] / "assets" / "portfolio.ico"
    icon_path.parent.mkdir(exist_ok=True)
    image.resize((256, 256), Image.Resampling.LANCZOS).save(
        icon_path, format="ICO", sizes=[(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)]
    )


if __name__ == "__main__":
    main()

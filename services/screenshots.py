"""Local-only image preparation. Only the resulting bytes are sent on extraction."""
import io

from PIL import Image, ImageDraw, ImageOps


def prepare_image(data, crop=None, redactions=()):
    if len(data) > 20 * 1024 * 1024:
        raise ValueError("Screenshots must be at most 20 MB each")
    with Image.open(io.BytesIO(data)) as original:
        if original.width * original.height > 25_000_000:
            raise ValueError("Screenshot dimensions are too large; crop it before uploading")
        image = ImageOps.exif_transpose(original).convert("RGB")
    if crop:
        left, top, right, bottom = crop
        if not (0 <= left < right <= image.width and 0 <= top < bottom <= image.height):
            raise ValueError("Crop must be within the original image")
        image = image.crop(crop)
    draw = ImageDraw.Draw(image)
    for left, top, width, height in redactions:
        if left < 0 or top < 0 or width <= 0 or height <= 0 or left + width > image.width or top + height > image.height:
            raise ValueError("Redaction rectangles must fit within the cropped image")
        draw.rectangle((left, top, left + width - 1, top + height - 1), fill="black")
    output = io.BytesIO()
    image.save(output, format="PNG")  # Removes EXIF and other original metadata.
    return output.getvalue(), image.size

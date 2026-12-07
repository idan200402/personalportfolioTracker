import io

import pytest
from PIL import Image

from services.screenshots import prepare_image


def test_crop_redact_only_processed_pixels_remain():
    output = io.BytesIO()
    Image.new("RGB", (20, 20), "white").save(output, format="PNG")
    processed, size = prepare_image(output.getvalue(), (5, 5, 15, 15), [(0, 0, 5, 5)])
    assert size == (10, 10)
    image = Image.open(io.BytesIO(processed))
    assert image.getpixel((0, 0)) == (0, 0, 0)
    assert image.getpixel((9, 9)) == (255, 255, 255)
    with pytest.raises(ValueError):
        prepare_image(output.getvalue(), (20, 0, 10, 10))

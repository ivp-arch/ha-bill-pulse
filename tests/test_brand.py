"""The integration ships its brand images in custom_components/bill_pulse/brand/."""

from pathlib import Path

import pytest
from PIL import Image

BRAND = Path(__file__).parent.parent / "custom_components" / "bill_pulse" / "brand"
PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"


@pytest.mark.parametrize(("name", "size"), [("icon.png", 256), ("icon@2x.png", 512)])
def test_icon(name: str, size: int) -> None:
    path = BRAND / name
    assert path.is_file()
    assert path.read_bytes().startswith(PNG_SIGNATURE)

    with Image.open(path) as image:
        assert image.format == "PNG"
        assert image.size == (size, size)
        assert image.mode == "RGBA"
        # The rounded square leaves the corners transparent; the centre is opaque.
        assert image.getpixel((0, 0))[3] == 0
        assert image.getpixel((size - 1, size - 1))[3] == 0
        assert image.getpixel((size // 2, size // 2))[3] == 255

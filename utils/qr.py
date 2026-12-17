"""QR code generation for subscription links."""

from __future__ import annotations

import io
from typing import TYPE_CHECKING

import qrcode
from qrcode.constants import ERROR_CORRECT_M

if TYPE_CHECKING:  # pragma: no cover
    from aiogram.types import BufferedInputFile


def render_qr_png_bytes(data: str, *, box_size: int = 8, border: int = 2) -> bytes:
    """Render ``data`` as a PNG byte string."""
    if not data:
        raise ValueError("cannot build a QR code for an empty value")
    qr = qrcode.QRCode(error_correction=ERROR_CORRECT_M, box_size=box_size, border=border)
    qr.add_data(data)
    qr.make(fit=True)
    image = qr.make_image(fill_color="black", back_color="white")
    buffer = io.BytesIO()
    image.save(buffer, format="PNG")
    return buffer.getvalue()


def build_qr_file(data: str, filename: str = "subscription_qr.png") -> "BufferedInputFile":
    from aiogram.types import BufferedInputFile

    return BufferedInputFile(render_qr_png_bytes(data), filename=filename)

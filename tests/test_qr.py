"""The QR code itself."""

import pytest

from odooterm import qr

#: made with the Python library that Odoo uses, one number per row
EXPECTED = ("1fc77f 105d41 17475d 17595d 17495d 105241 1fd57f 000800 1f72aa 01111d 0dc146 0a958f 005243 0018f8 1fd78a "
            "1047ae 175d43 175848 175f88 105ca4 1fda62")


def test_pattern():
    rows = ["".join("1" if dark else "0" for dark in row) for row in qr.matrix("Odoo Terminal")]
    assert " ".join(f"{int(row, 2):06x}" for row in rows) == EXPECTED


def test_size_and_room():
    assert [len(qr.matrix("a" * size)) for size in (17, 18, 106, 134, 230)] == [21, 25, 37, 41, 53]
    code = qr.lines("a" * 134, 24, 80)
    assert len(code) <= 24 and {len(line) for line in code} == {47}
    assert all(line[:3] == "   " for line in code)  # a light edge
    assert qr.lines("a" * 134, 20, 80) == [] == qr.lines("a" * 134, 40, 30)
    with pytest.raises(ValueError):
        qr.matrix("a" * 231)

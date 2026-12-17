"""Unit conversion and input validation.

The single most important rule of this project: 1 GB == 1024**3 bytes, and the
value must come from the PasarGuard SDK so the bot and the panel agree.
"""

from __future__ import annotations

from pasarguard import Tools

from utils import validators


def test_gb_to_bytes_matches_pasarguard_sdk():
    for gb in (1, 2, 5, 10, 20, 30, 50, 0.5):
        assert validators.gb_to_bytes(gb) == Tools.gb(gb)
    assert validators.gb_to_bytes(1) == 1024**3
    assert validators.gb_to_bytes(10) == 10 * 1024**3


def test_bytes_to_gb_roundtrip():
    assert validators.bytes_to_gb(validators.gb_to_bytes(7)) == 7.0
    assert validators.bytes_to_gb(None) == 0.0
    assert validators.bytes_to_gb(0) == 0.0


def test_format_toman_groups_with_persian_separator():
    assert validators.format_toman(10000) == "10٬000"
    assert validators.format_toman(1250000) == "1٬250٬000"
    assert validators.format_toman(0) == "0"
    assert validators.format_toman(-5000) == "-5٬000"


def test_format_bytes():
    assert validators.format_bytes(None) == "نامشخص"
    assert validators.format_bytes(1024**3) == "1 GiB"
    assert validators.format_bytes(1536) == "1.5 KiB"


def test_parse_int():
    assert validators.parse_int("10") == 10
    assert validators.parse_int("1٬000") == 1000
    assert validators.parse_int(" 5 ") == 5
    assert validators.parse_int("+7") == 7
    assert validators.parse_int(True) is None
    assert validators.parse_int("abc") is None
    assert validators.parse_int(None) is None
    assert validators.parse_int(3.0) == 3
    assert validators.parse_int(3.5) is None


def test_parse_positive_int():
    assert validators.parse_positive_int("4") == 4
    assert validators.parse_positive_int("0") is None
    assert validators.parse_positive_int("-2") is None


def test_validate_panel_username():
    assert validators.validate_panel_username("PgAbc123") == "pgabc123"
    assert validators.validate_panel_username("ok_name") == "ok_name"
    assert validators.validate_panel_username("ab") is None  # too short
    assert validators.validate_panel_username("x" * 33) is None  # too long
    assert validators.validate_panel_username("bad name") is None
    assert validators.validate_panel_username("") is None


def test_validate_volume_and_duration_bounds():
    assert validators.validate_volume_gb(5, minimum=1, maximum=500) == 5
    assert validators.validate_volume_gb(0, minimum=1, maximum=500) is None
    assert validators.validate_volume_gb(501, minimum=1, maximum=500) is None
    assert validators.validate_volume_gb("10", minimum=1, maximum=500) == 10

    allowed = (30, 60, 90)
    assert validators.validate_duration_days(30, allowed) == 30
    assert validators.validate_duration_days(45, allowed) is None


def test_ensure_aware():
    from datetime import datetime, timezone

    naive = datetime(2026, 1, 1)
    assert validators.ensure_aware(naive).tzinfo == timezone.utc
    aware = datetime(2026, 1, 1, tzinfo=timezone.utc)
    assert validators.ensure_aware(aware) is aware
    assert validators.ensure_aware(None) is None

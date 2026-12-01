"""Direct SE1 redaction checks with fictional inputs and no service fixtures."""

import re
from collections.abc import Callable
from urllib.parse import quote

import pytest
from app.cli.daily_bars_se1 import _sensitive_text

FICTIONAL_VALUE = "FAKE-LIC-0000abcd"
REDACTION = re.compile(
    "|".join(re.escape(value) for value in (quote(FICTIONAL_VALUE, safe=""), FICTIONAL_VALUE)),
    re.IGNORECASE,
)


def _unicode_escapes(text: str) -> str:
    return "".join(f"\\u{ord(char):04x}" for char in text)


def _backslash_layers(text: str, layers: int) -> str:
    encoded = _unicode_escapes(text)
    for _ in range(layers - 1):
        encoded = encoded.replace("\\", "\\\\")
    return encoded


def _url_layers(text: str, layers: int) -> str:
    encoded = "".join(f"%{ord(char):02X}" for char in text)
    for _ in range(layers - 1):
        encoded = quote(encoded, safe="")
    return encoded


def _alternating_layers(text: str, layers: int) -> str:
    encoded = _unicode_escapes(text)
    for layer in range(layers - 1):
        if layer % 2 == 0:
            encoded = quote(encoded, safe="")
        else:
            encoded = encoded.replace("\\", "\\\\")
    return encoded


@pytest.mark.parametrize(
    ("encode", "layers"),
    [
        pytest.param(_url_layers, 1, id="url-1"),
        pytest.param(_url_layers, 2, id="url-2"),
        pytest.param(_url_layers, 3, id="url-3"),
        pytest.param(_url_layers, 4, id="url-4"),
        pytest.param(_url_layers, 5, id="url-5"),
        pytest.param(_backslash_layers, 4, id="backslash-4"),
        pytest.param(_backslash_layers, 5, id="backslash-5"),
        pytest.param(_alternating_layers, 6, id="alternating-6"),
        pytest.param(_alternating_layers, 8, id="alternating-8"),
        pytest.param(_url_layers, 9, id="url-9"),
    ],
)
def test_sensitive_text_detects_encoded_credential(
    encode: Callable[[str, int], str], layers: int
) -> None:
    assert _sensitive_text(f"echo: {encode(FICTIONAL_VALUE, layers)}", REDACTION) is True


def test_sensitive_text_rejects_still_changing_at_decode_limit() -> None:
    body = f"echo: {_url_layers('plain price 10.25', 9)}"
    assert _sensitive_text(body, REDACTION) is True


@pytest.mark.parametrize(
    "body",
    [
        pytest.param(
            f"echo: {_backslash_layers('plain price 10.25', 8)}", id="backslash-8"
        ),
        pytest.param(f"echo: {_url_layers('plain price 10.25', 8)}", id="url-8"),
        pytest.param(
            '[{"t":"2026-12-01","o":10.1,"h":10.2,"l":10.0,"c":10.15,"v":100,"a":1010,"sf":0}]',
            id="price-json",
        ),
        pytest.param(r"echo: already\data\699999.SH.csv", id="backslash-path"),
    ],
)
def test_sensitive_text_allows_ordinary_text(body: str) -> None:
    assert _sensitive_text(body, REDACTION) is False

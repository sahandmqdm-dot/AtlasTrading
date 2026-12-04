from dataclasses import replace

import pytest

from atlas.config import settings


@pytest.mark.parametrize("invalid_url", ["http://www.okx.com", "https://", "https://okx.com?key=x"])
def test_okx_api_base_url_requires_valid_https_origin(invalid_url):
    with pytest.raises(ValueError, match="OKX_API_BASE_URL"):
        replace(settings, okx_api_base_url=invalid_url).validate()


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("market_data_provider", "unsupported_spot"),
        ("market_data_provider", "unknown"),
        ("futures_market_data_provider", "unsupported_futures"),
        ("futures_market_data_provider", "unknown"),
    ],
)
def test_unsupported_provider_names_are_rejected(field, value):
    with pytest.raises(ValueError, match="MARKET_DATA_PROVIDER|FUTURES_MARKET_DATA_PROVIDER"):
        replace(settings, **{field: value}).validate()


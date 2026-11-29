"""Synthetic only; no provider payload, transport or credential."""
import pytest
from scripts import secondary_daily_adapter as adapter


DAY = "2026-10-09"
AS_OF = "2026-10-12"
ROW = b'[{"date":"2026-10-09","open":97,"high":103,"low":96,"close":101.0020,"adjusted_close":99.9,"volume":1200}]'


def normalize(raw=ROW, **overrides):
    args = {"provider_symbol": "SOXX.US", "previous_session": DAY, "report_date": AS_OF}
    args.update(overrides)
    return adapter.normalize_eodhd_prior_close(raw, **args)


def test_only_dated_unadjusted_close_is_returned_not_an_admitted_fact():
    assert normalize() == {
        "schema_version":"secondary-prior-close-candidate/v1",
        "provider":"eodhd_eod", "provider_symbol":"SOXX.US", "symbol":"SOXX",
        "trade_date":DAY, "report_date":AS_OF,
        "close_decimal":"101.0020", "price_context":"provider_unadjusted_daily_close",
        "identity_verification":"request_bound_only",
        "market_fact_authority":False, "promotion_required":True,
        "official_close_claim":False, "volume_eligible":False, "technical_eligible":False,
    }


@pytest.mark.parametrize("raw",[
    b"[]", b"{}", b'{"code":403,"message":"fixture"}',
    ROW.replace(b"10-09", b"10-12"),
    ROW.replace(b'"close":101.0020,', b""),
    ROW.replace(b"101.0020", b"true"), ROW.replace(b"101.0020", b"-1"),
    ROW.replace(b"101.0020", b"NaN"), ROW.replace(b"101.0020", b'"101.0020"'),
    ROW.replace(b'"volume":1200', b'"volume":NaN'),
    ROW.replace(b'"open":97', b'"open":Infinity'),
    ROW.replace(b"101.0020", b"1e9999999999999999999999999999"),
    ROW.replace(b"101.0020", b"1e-999"), ROW.replace(b"101.0020", b'101,"close":102'),
    ROW.replace(b'"volume":1200', b'"unexpected":"not retained"'),
    ROW[:-1]+b','+ROW[1:], b" "*24001,
])
def test_invalid_or_ambiguous_data_is_not_promoted(raw):
    with pytest.raises(ValueError, match="EODHD prior-close candidate rejected"):
        normalize(raw)


@pytest.mark.parametrize("options", [
    {"provider_symbol":"SOXX"}, {"provider_symbol":"SOXX.US?api_token=fixture"},
    {"provider_symbol":"SPY.US"}, {"previous_session":"20261009"},
    {"report_date":"20261012"}, {"report_date":DAY}, {"report_date":"2026-10-08"},
])
def test_requested_scope_is_exact_and_previous_only(options):
    with pytest.raises(ValueError, match="EODHD prior-close candidate rejected"):
        normalize(**options)

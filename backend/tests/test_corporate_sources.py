"""Synthetic fixtures only. No credit rating or market request leaves the test process."""
from datetime import date, datetime, timedelta
from decimal import Decimal
from urllib.parse import parse_qs

import httpx
import pytest

from app.bonds.payments import MOSCOW
from app.integrations import cbr_ratings as cbr
from app.integrations.moex.client import MarketError
from app.market.corporate import CorporateData, parse_board
from app.market.sync import now

ISIN, INN = "RU0000000001", "1234567890"
TODAY = date(2026, 12, 1)
ROW = dict(kraName="АКРА (АО)", isin=ISIN, inn=INN, ratingAction="AF – подтверждение", ratingValue="AA-(RU)",
           objectType="TBND – облигация", releaseDate="01.10.2026")


def page(*rows):
    return dict(pageCount=1, pageNumber=1, itemCount=len(rows), itemList=list(rows))


def test_latest_including_downgrade_and_separate_agencies():
    data = page({**ROW, "ratingAction": "DG", "ratingValue": "BBB(RU)", "releaseDate": "21.11.2026"},
                ROW, {**ROW, "kraName": 'АО "Эксперт РА"', "ratingValue": "ruAAA"})
    result = cbr.parse_ratings(data, ISIN, INN, TODAY)
    assert result["acra"]["level"] == "BBB" and result["expert"]["level"] == "AAA"
    assert cbr.parse_ratings(page(), ISIN, INN, TODAY) == {}


@pytest.mark.parametrize("change,code", [
    ({"ratingAction": "WD", "ratingValue": None}, "rating_withdrawn"),
    ({"ratingValue": "ruAAA"}, "rating_unverified"),
    ({"ratingAction": "?"}, "rating_unverified"),
    ({"releaseDate": "01.10.2024"}, "rating_old"),
])
def test_unusable_credit(change, code):
    assert cbr.parse_ratings(page({**ROW, **change}), ISIN, INN, TODAY)["acra"]["error"] == code


def test_withdrawal_wins_same_day_and_no_resurrection():
    result = cbr.parse_ratings(page(ROW, {**ROW, "ratingAction": "WD – отзыв"},
                                    {**ROW, "releaseDate": "20.09.2026"}), ISIN, INN, TODAY)
    assert result["acra"] == {"error": "rating_withdrawn"}


@pytest.mark.parametrize("data,code", [
    (page({**ROW, "isin": "RU0000000002"}), "rating_identity"),
    (page({**ROW, "inn": "0123456789"}), "rating_identity"),
    (page({**ROW, "objectType": "OTHER"}), "rating_identity"),
    (page({**ROW, "releaseDate": "01.01.2030"}), "rating_incomplete"),
    ({**page(ROW), "pageCount": 2}, "rating_incomplete"),
    ({**page(ROW), "itemCount": 2}, "rating_incomplete"),
    ({"captchaResult": False}, "rating_manual"),
])
def test_no_guessing_from_partial_search(data, code):
    with pytest.raises(cbr.RatingError, match=code):
        cbr.parse_ratings(data, ISIN, INN, TODAY)


def test_anonymous_public_form_only_sends_isin_and_form_fields():
    def handle(request):
        assert request.url.host == "ratings.cbr.ru" and "authorization" not in request.headers
        if request.method == "GET":
            html = """<form name="prrForm"></form><script>{'bitrix_sessid':'%s'}</script>""" % ("a" * 32)
            return httpx.Response(200, text=html, headers={"set-cookie": "temporary=1"})
        assert request.method == "POST" and request.headers["cookie"] == "temporary=1"
        fields = parse_qs(request.content.decode())
        assert fields == {"sessid": ["a" * 32], "fields[isin]": [ISIN], "fields[formSearh]": ["quick"]}
        return httpx.Response(200, json={"status": "success", "data": page(ROW)})
    with httpx.Client(base_url=cbr.BASE, transport=httpx.MockTransport(handle)) as client:
        assert cbr.lookup(client, ISIN, INN, TODAY)["acra"]["level"] == "AA-"


def test_opaque_search_failure_is_not_an_absent_or_withdrawn_rating():
    def handle(request):
        if request.method == "GET":
            html = """<form name="prrForm"></form><script>{'bitrix_sessid':'%s'}</script>""" % ("a" * 32)
            return httpx.Response(200, text=html)
        return httpx.Response(200, json={"status": "error", "data": None,
                                         "errors": [{"message": "Array", "code": 0, "customData": None}]})
    with httpx.Client(base_url=cbr.BASE, transport=httpx.MockTransport(handle)) as client:
        with pytest.raises(cbr.RatingError, match="rating_no_result"):
            cbr.lookup(client, ISIN, INN, TODAY)


def test_rate_limit_stops_entire_group_and_new_groups(monkeypatch):
    calls = []

    def handle(request):
        calls.append(request.method)
        return httpx.Response(429)
    monkeypatch.setattr(cbr, "public_client", lambda: httpx.Client(base_url=cbr.BASE, transport=httpx.MockTransport(handle)))
    cache = CorporateData()
    keys = [(ISIN, INN), ("RU0000000002", INN)]
    cache.refresh_ratings(keys)
    cache.refresh_ratings(keys[::-1])
    assert calls == ["GET"]
    assert cache.cached(keys[1], now())[2] == "rating_manual"


def test_turnover_requires_trading_date_currency_identity_and_both_tables():
    at = datetime(2026, 11, 12, 15, tzinfo=MOSCOW)
    sec = dict(SECID="A", ISIN=ISIN, BOARDID="TQCB", STATUS="A", FACEUNIT="RUB", CURRENCYID="SUR", LOTSIZE=1,
               BONDSUBTYPE="До погашения", OFFERDATE=None, PUTOPTIONDATE=None, CALLOPTIONDATE=None)
    md = dict(SECID="A", BOARDID="TQCB", TRADINGSTATUS="T", VALTODAY_RUR=Decimal("4444.55"), NUMTRADES=17,
              SYSTIME="2026-11-12 14:45:00")
    assert parse_board([sec], [md], at)["A", ISIN]["turnover"] == Decimal("4444.55")
    for update in (dict(OFFERDATE="2030-01-01"), dict(CALLOPTIONDATE="2030-01-01"), dict(CURRENCYID="CNY")):
        assert not parse_board([{**sec, **update}], [md], at)
    for update in (dict(NUMTRADES=0), dict(VALTODAY_RUR=None), dict(TRADINGSTATUS="N")):
        assert not parse_board([sec], [{**md, **update}], at)
    with pytest.raises(MarketError):
        parse_board([sec], [md], at + timedelta(days=1))
    with pytest.raises(MarketError):
        parse_board([sec], [md, md], at)
    with pytest.raises(MarketError):
        parse_board([sec], [{**md, "BOARDID": "TQOB"}], at)

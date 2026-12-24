"""Offline examples only. A matching market observation never certifies order submission."""
from decimal import Decimal as D
from types import SimpleNamespace

import httpx
import pytest

from app.bonds.math import Terms, estimate
from app.integrations.bcs.price_units import check
from app.integrations.moex.client import MoexClient, MarketError


@pytest.mark.parametrize("face,tick,percent,accrued,clean,gross", [
    pytest.param("1000", "0.001", "49.430", "4.28", "494.30", "498.58", id="TQOB-SU26238RMFS4"),
    pytest.param("1000", "0.01", "95.98", "0.38", "959.80", "960.18", id="TQCB-RU000A10C8C0"),
    pytest.param("700", "0.01", "105.75", "0.92", "740.25", "741.17", id="TQCB-RU000A10ASC6"),
])
def test_bcs_card_amount_before_fees(face, tick, percent, accrued, clean, gross):
    # Historical card values, 2026-12-24. No order preview or broker request.
    terms = Terms(face=D(face), accrued=D(accrued), lot_size=1, tick=D(tick))
    result = estimate(terms, lots=1, price_pct=D(percent), fee_pct=None, budget=None)
    row = result["selected"]
    assert row["clean"] == D(clean) and row["accrued"] == D(accrued)
    assert row["gross"] == D(gross)
    assert row["fee"] is None and row["total"] is None
    assert result["execution_ready"] is False


@pytest.mark.parametrize("face,tick,percent,accrued,clean,total", [
    pytest.param("1000", "0.001", "49.497", "4.47", "494.97", "499.44", id="TQOB-SU26238RMFS4"),
    pytest.param("1000", "0.01", "96.04", "0.76", "960.40", "961.16", id="TQCB-RU000A10C8C0"),
    pytest.param("700", "0.01", "105.76", "1.38", "740.32", "741.70", id="TQCB-RU000A10ASC6"),
])
def test_bcs_limit_form_one_lot_preview(face, tick, percent, accrued, clean, total):
    # BCS web form on 2026-12-24, one bond per lot, displayed commission zero.
    # These are calculator inputs only. They cannot establish HTTP order price units.
    terms = Terms(face=D(face), accrued=D(accrued), lot_size=1, tick=D(tick))
    result = estimate(terms, lots=1, price_pct=D(percent), fee_pct=D("0"), budget=None)
    row = result["selected"]
    assert row["units"] == 1
    assert row["clean"] == D(clean) and row["accrued"] == D(accrued)
    assert row["fee"] == 0 and row["gross"] == row["total"] == D(total)
    assert result["execution_ready"] is False


def sample(board="TQCB"):
    issue = dict(SECID="TEST", BOARDID=board, FACEVALUE=750, FACEVALUEONSETTLEDATE=750, FACEUNIT="SUR",
                 CURRENCYID="RUB", LOTSIZE=1, MINSTEP=D("0.01"), ACCRUEDINT=D("1.45"))
    trade = dict(SECID="TEST", BOARDID=board, LAST=D("99.97"), QTY=3, VALUE=D("2249.33"),
                 YIELD=D("17.5"), SYSTIME="2026-03-19 18:02:01")
    quote = dict(ticker="TEST", classCode=board, last=D("99.97"), bid=D("99.96"), offer=100,
                 dateTime="2026-03-19T15:02:03.000Z")
    book = dict(ticker="TEST", classCode=board, bids=[dict(price=D("99.96"))], asks=[dict(price=100)],
                dateTime="2026-03-19T15:02:00.000Z")
    return issue, trade, quote, book


def run(rows, board="TQCB"):
    moex = SimpleNamespace(last_bond_trade=lambda *_: rows[:2])
    broker = SimpleNamespace(market_quote=lambda *_: {"quote": rows[2]},
                             market_book=lambda *_, depth: {"book": rows[3]})
    result = check(moex, broker, "TEST", board)
    assert not result["execution_ready"] and result["order_price"] == "unverified"
    return result


@pytest.mark.parametrize("board", ["TQOB", "TQCB"])
def test_clean_value_rounded_only_after_multiplication(board):
    rows = sample(board)
    result = run(rows, board)
    assert result["observation"] == "percent_supported"
    assert result["clean_unit_rub"] == D("749.775") and result["turnover_rub"] == D("2249.33")


@pytest.mark.parametrize("index,patch,reason", [
    (0, {"FACEVALUEONSETTLEDATE":700}, "face_change"),
    (0, {"CURRENCYID":"USD"}, "unsupported_terms"), (0, {"LOTSIZE":2}, "unsupported_terms"),
    (1, {"LAST":None}, "no_last_trade"), (1, {"QTY":D("0.5")}, "invalid_trade"),
    (1, {"VALUE":D("299.91")}, "turnover_mismatch"), (1, {"VALUE":D("2253.68")}, "turnover_mismatch"),
    (1, {"VALUE":True}, "incomplete_observation"),
    (1, {"BOARDID":"TQOB"}, "identity"), (2, {"last":D("17.5")}, "different_last"),
    (2, {"dateTime":"2026-03-18T15:02:03Z"}, "different_observations"),
    (2, {"dateTime":"2026-03-19T15:02:03"}, "incomplete_observation"),
    (3, {"asks":[]}, "incomplete_observation"), (3, {"ticker":"OTHER"}, "identity"),
    (3, {"dateTime":"2026-03-19T14:55:03Z"}, "different_observations"),
    (3, {"bids":[{"price":D("99.95")}]}, "book_mismatch"),
])
def test_missing_or_inconsistent_evidence(index, patch, reason):
    rows = sample()
    rows[index].update(patch)
    assert run(rows)["observation"] == reason


def test_percent_and_currency_cannot_be_distinguished_at_par_100():
    rows = sample()
    rows[0].update(FACEVALUE=100, FACEVALUEONSETTLEDATE=100)
    rows[1].update(VALUE=D("299.91"))
    assert run(rows)["observation"] == "ambiguous_scale"


def test_iss_rejects_identity_mixup_in_single_board_request():
    def handle(req):
        assert req.url.path.endswith("/boards/TQOB/securities/TEST.json")
        return httpx.Response(200, json={
            "securities":dict(columns=["SECID", "BOARDID"],data=[["TEST","TQOB"]]),
            "marketdata":dict(columns=["SECID","BOARDID"],data=[["TEST","TQCB"]])})
    with MoexClient(transport=httpx.MockTransport(handle)) as client:
        with pytest.raises(MarketError, match="trade_identity_unverified"):
            client.last_bond_trade("TEST","TQOB")

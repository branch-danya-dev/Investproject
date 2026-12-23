from datetime import timedelta
from decimal import Decimal
from types import SimpleNamespace

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from app.config import Settings
from app.integrations.moex.client import MoexClient, MarketError
from app.main import create_app
from app.market.models import Base, Instrument, Snapshot, ScheduleEvent, SyncState, QuoteSample
from app.market.service import MarketService
from app.market.sync import Synchronizer, fresh, now, sync_lock, quote_source_time

SEC = "SU26238RMFS4"
ISIN = "RU000A1038V6"
BOARD = "TQOB"
ENTRY = dict(secid=SEC, board=BOARD, isin=ISIN, name="ОФЗ 26238", active=True)


class Fake:
    fail = None
    offers = [{"OFFERDATE": "2028-01-01", "VALUE": "1000.000000000000000001", "SECID": SEC}]
    incomplete = False

    def __enter__(self): return self
    def __exit__(self, *args): pass
    def registry(self):
        if self.fail == "registry": raise MarketError("moex_dns_error")
        return {BOARD: ([ENTRY], self.incomplete), "TQCB": ([], False)}
    def bond(self, *args):
        if self.fail == "bond": raise MarketError("moex_dns_error")
        return dict(isin=ISIN, nominal=Decimal("1000.000000000000000001"), lot_size=1,
                    face_currency="RUB", market_row_available=True, last_price_pct=Decimal("99.123456789012345678"),
                    exchange_yield_pct=None, market_system_time="2027-01-01 10:00:00")
    def schedule(self, secid, block):
        if self.fail == block: raise MarketError("moex_dns_error")
        rows = {"coupons": [{"COUPONDATE": "2028-01-01", "VALUE": None, "SECID": SEC}],
                "amortizations": [{"AMORTDATE": "2041-05-15", "VALUE": 1000, "DATA_SOURCE": "maturity"}],
                "offers": self.offers}[block]
        return SimpleNamespace(rows=rows, pagination_finished=True)


@pytest.fixture
def setup(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'market.sqlite'}")
    Base.metadata.create_all(engine)
    fake = Fake()
    settings = Settings(database_url=f"sqlite:///{tmp_path / 'market.sqlite'}", market_auto_sync=False)
    sync = Synchronizer(engine, settings, lambda: fake)
    yield engine, settings, sync, fake
    engine.dispose()


def test_registry_idempotence_and_incomplete_retains_old(setup):
    engine, _, sync, fake = setup
    assert sync.registry() == "success"
    assert sync.registry() == "cached"
    assert sync.registry(force=True) == "success"
    with Session(engine) as s, s.begin():
        s.add(Instrument(secid="OLD", board=BOARD, isin=ISIN, name="Old", active=True, seen_at=now()))
    fake.incomplete = True
    sync.registry(force=True)
    with Session(engine) as s:
        assert s.get(Instrument, ("OLD", BOARD)).active
        assert len(list(s.scalars(select(Instrument)))) == 2
    fake.incomplete = False
    sync.registry(force=True)
    with Session(engine) as s:
        assert s.get(Instrument, ("OLD", BOARD)).active is False


def test_atomic_schedule_failure_and_decimal_persistence(setup):
    engine, _, sync, fake = setup
    sync.registry()
    sync.instrument(SEC, BOARD)
    sync.instrument(SEC, BOARD, force=True)
    with Session(engine) as s:
        assert s.get(Snapshot, (SEC, BOARD)).nominal == Decimal("1000.000000000000000001")
        events = list(s.scalars(select(ScheduleEvent)))
        assert len(events) == 3 and next(e for e in events if e.kind == "coupon").amount is None
        assert len(list(s.scalars(select(QuoteSample)))) == 1
    fake.fail = "offers"
    sync.instrument(SEC, BOARD, force=True)
    with Session(engine) as s:
        assert len(list(s.scalars(select(ScheduleEvent)))) == 3
        assert s.get(SyncState, f"schedule:{SEC}:{BOARD}").result == "failed"
    fake.fail = None
    fake.offers = []
    sync.instrument(SEC, BOARD, force=True)
    with Session(engine) as s:
        assert len(list(s.scalars(select(ScheduleEvent).where(ScheduleEvent.kind == "offer")))) == 1
        assert s.get(SyncState, f"schedule:{SEC}:{BOARD}").incomplete


def test_missing_offers_and_legacy_schedule_refresh_are_independent_of_cash_payments(setup):
    engine, _, sync, fake = setup
    fake.offers = []
    sync.registry()
    sync.instrument(SEC, BOARD)
    with Session(engine) as s, s.begin():
        assert s.get(SyncState, f"schedule:{SEC}:{BOARD}").incomplete
        assert s.get(SyncState, f"amortizations:{SEC}:{BOARD}").result == "success"
        marker = s.get(SyncState, f"coupons:{SEC}:{BOARD}")
        assert marker.result == "success"
        s.delete(marker)  # Simulate the combined quality flag stored by older versions.
    assert sync.instrument(SEC, BOARD) == "attempted"
    assert sync.instrument(SEC, BOARD) == "cached"
    with Session(engine) as s:
        assert s.get(SyncState, f"coupons:{SEC}:{BOARD}").result == "success"


def test_failure_retains_snapshot_and_staleness(setup):
    engine, settings, sync, fake = setup
    sync.registry()
    sync.instrument(SEC, BOARD)
    fake.fail = "bond"
    sync.instrument(SEC, BOARD, force=True)
    service = MarketService(engine, settings)
    try:
        card = service.card(SEC, BOARD)
        assert card["nominal"] == Decimal("1000.000000000000000001")
        assert not card["quality"]["spec"]["fresh"]
        assert card["quality"]["spec"]["result"] == "failed"
        with Session(engine) as s:
            state = s.get(SyncState, f"quote:{SEC}:{BOARD}")
            assert fresh(state, 300, now())
            assert not fresh(state, 300, now() + timedelta(days=1))
    finally:
        service.close()


def test_offer_dates_from_iss_survive_restart_but_retained_windows_are_disabled(setup):
    engine, settings, sync, fake = setup
    sync.registry()
    date = (now() + timedelta(days=8)).date().isoformat()
    start = (now() + timedelta(days=2)).date().isoformat()
    end = (now() + timedelta(days=6)).date().isoformat()
    get_bond = fake.bond
    fake.bond = lambda *args: dict(get_bond(*args), offer_date=date)
    fake.offers = [{"OFFERDATE": date, "OFFERDATESTART": start, "OFFERDATEEND": end}]
    sync.instrument(SEC, BOARD)

    def fetch():
        with TestClient(create_app(settings, engine)) as client:
            data = client.get(f"/api/market/instruments/{SEC}/{BOARD}").json()["corporate_events"]
            return [e for e in data["events"] if e["kind"] == "offer"]

    assert fetch()[0]["window_end"] == end
    fake.offers = []
    sync.instrument(SEC, BOARD, force=True)
    assert fetch()[0]["source"] == "OFFERDATE"
    assert fetch()[0]["window_end"] is None
    fake.bond = get_bond
    sync.instrument(SEC, BOARD, force=True)
    assert fetch() == []


def test_lock_and_search_persistence(setup):
    engine, settings, sync, _ = setup
    sync.registry()
    with sync_lock(engine):
        assert sync.instrument(SEC, BOARD) == "busy"
    sync.instrument(SEC, BOARD)
    with TestClient(create_app(settings, engine)) as client:
        assert client.get("/api/market/instruments", params={"q": ISIN}).json()[0]["secid"] == SEC
        card = client.get(f"/api/market/instruments/{SEC}/{BOARD}").json()
        assert card["nominal"] == "1000.000000000000000001"
    with TestClient(create_app(settings, engine)) as client:
        assert client.get(f"/api/market/instruments/{SEC}/{BOARD}").status_code == 200


def test_registry_pagination_and_repeated_pages():
    calls = []
    def handler(req):
        path = req.url.path
        if path == "/iss/securities.json":
            start = int(req.url.params["start"])
            calls.append(start)
            rows = [[SEC, ISIN]] if start == 0 else []
            return httpx.Response(200, json={"securities": {"columns": ["SECID", "ISIN"], "data": rows}})
        board = "TQOB" if "/TQOB/" in path else "TQCB"
        rows = [[SEC, ISIN, board, "A", "Fixed", "2030-01-03", "SUR"]]
        columns = ["SECID", "ISIN", "BOARDID", "STATUS", "BONDTYPE", "MATDATE", "FACEUNIT"]
        return httpx.Response(200, json={"securities": {"columns": columns, "data": rows}})
    with MoexClient(transport=httpx.MockTransport(handler)) as client:
        result = client.registry()
    assert calls == [0, 1] and len(result[BOARD][0]) == 1
    entry = result[BOARD][0][0]
    assert (entry["bond_type"], entry["registry_maturity"], entry["registry_currency"]) == ("Fixed", "2030-01-03", "SUR")
    def repeat(req):
        return httpx.Response(200, json={"securities": {"columns": ["SECID", "ISIN"], "data": [[SEC, ISIN]]}})
    with MoexClient(transport=httpx.MockTransport(repeat)) as client:
        with pytest.raises(MarketError, match="invalid_registry_page"):
            client.registry()


def test_source_time_uses_update_clock():
    assert quote_source_time({"market_system_time": "2027-01-01 10:00:00",
                              "market_update_time": "09:59:00"}) == "2027-01-01T09:59:00+03:00"
    assert quote_source_time({"market_system_time": "2027-01-01 10:00:00"}) is None

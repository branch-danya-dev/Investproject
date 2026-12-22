from types import SimpleNamespace

from app.integrations.moex import cli


def test_bcs_environment_is_explicit_and_never_printed(monkeypatch, capsys):
    class FakeMoex:
        def __init__(self, **kwargs): pass
        def __enter__(self): return self
        def __exit__(self, *args): pass
        def bond(self, *args): return {"isin": "RU000A1038V6", "market_row_available": True}
        def schedule(self, *args):
            return SimpleNamespace(rows=[], pages=1, stop="empty_page", pagination_finished=True)

    class FakeBcs:
        def __init__(self, token): assert token == "synthetic-read-token"
        def __enter__(self): return self
        def __exit__(self, *args): pass
        def verify_authorization(self): pass
        def market_quote(self, *args): return {"quote": {}}
        def market_book(self, *args): return {"book": {}}

    monkeypatch.setenv("BCS_READ_ONLY_REFRESH_TOKEN", "synthetic-read-token")
    monkeypatch.setattr(cli, "MoexClient", FakeMoex)
    monkeypatch.setattr(cli, "BcsReadOnly", FakeBcs)
    monkeypatch.setattr(cli.sys, "argv", ["cli", "--bcs-from-env"])
    assert cli.main() == 0
    output = capsys.readouterr().out
    assert "PASS BCS authorization" in output
    assert "synthetic-read-token" not in output

"""Public instrument/schedule check; optional BCS market data only."""
import argparse
from getpass import getpass
import json
import sys
import warnings

from app.integrations.moex.client import MoexClient, MarketError, EVENT_TABLES, json_safe, validate_instrument
from app.integrations.bcs.client import BcsReadOnly, BrokerError


def main():
    parser = argparse.ArgumentParser(description="M3 market data diagnostic")
    parser.add_argument("--secid", default="SU26238RMFS4")
    parser.add_argument("--board", choices=["TQOB", "TQCB"], default="TQOB")
    parser.add_argument("--bcs", action="store_true", help="Also verify BCS quotes and order book")
    parser.add_argument("--details", action="store_true", help="Print public market data locally")
    args = parser.parse_args()
    secid, board = args.secid.upper(), args.board
    failed = False
    details = {}
    try:
        validate_instrument(secid, board)
    except MarketError as exc:
        print("FAIL instrument:", exc.code)
        return 2
    with MoexClient() as moex:
        try:
            bond = moex.bond(secid, board)
            print("PASS MOEX bond:", bond["isin"], "; board =", board,
                  "; market row =", bond["market_row_available"])
            details["bond"] = bond
        except MarketError as exc:
            print("FAIL MOEX bond:", exc.code)
            failed = True
        for block in EVENT_TABLES:
            try:
                result = moex.schedule(secid, block)
                print("PASS" if result.pagination_finished else "WARN",
                      "MOEX", block + ":", "rows =", len(result.rows),
                      "; pages =", result.pages, "; stop =", result.stop)
                details[block] = {"rows": result.rows, "stop": result.stop}
                failed |= not result.pagination_finished
            except MarketError as exc:
                print("FAIL MOEX", block + ":", exc.code)
                failed = True
    if args.bcs:
        if not sys.stdin.isatty():
            print("Interactive terminal required for BCS.")
            return 2
        try:
            with warnings.catch_warnings():
                warnings.simplefilter("error")
                token = getpass("BCS refresh token (read only): ")
            with BcsReadOnly(token) as broker:
                del token
                broker.verify_authorization()
                print("PASS BCS authorization")
                for stage, call in (("quote", broker.market_quote), ("order_book", broker.market_book)):
                    try:
                        value = call(secid, board)
                        if value is None:
                            print("WARN BCS", stage + ": no market data")
                            failed = True
                        else:
                            print("PASS BCS", stage + ":", "response received; freshness/units require verification")
                            details[stage] = value
                    except BrokerError as exc:
                        print("FAIL BCS", stage + ":", exc.code, exc.diagnostic)
                        failed = True
        except (EOFError, Warning, KeyboardInterrupt):
            print("Secure input unavailable or cancelled.")
            return 2
        except BrokerError as exc:
            print("FAIL BCS authorization:", exc.code, exc.diagnostic)
            failed = True
    if args.details:
        print(json.dumps(json_safe(details), ensure_ascii=False, indent=2))
    print("Public prices may be delayed; schedule coverage and trading units are not yet accepted.")
    return int(failed)


if __name__ == "__main__":
    raise SystemExit(main())

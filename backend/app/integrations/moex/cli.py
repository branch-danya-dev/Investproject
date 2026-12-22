"""Public instrument/schedule check; optional BCS market data only."""
import argparse
from getpass import getpass
import json
import os
import sys
import warnings

from app.config import Settings
from app.integrations.moex.client import MoexClient, MarketError, EVENT_TABLES, json_safe, validate_instrument
from app.integrations.bcs.client import BcsReadOnly, BrokerError


def network_probe(secid, board, configured_trust_env):
    names = ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "NO_PROXY",
             "http_proxy", "https_proxy", "all_proxy", "no_proxy")
    proxy_present = any(os.environ.get(key) for key in names if key.lower() != "no_proxy")
    ca_present = any(os.environ.get(key) for key in ("SSL_CERT_FILE", "SSL_CERT_DIR"))
    print("MOEX configured route:", "environment" if configured_trust_env else "direct")
    print("Container proxy variables:", "present" if proxy_present else "absent")
    print("Container custom CA variables:", "present" if ca_present else "absent")
    modes = [("direct", False)]
    if proxy_present or ca_present or configured_trust_env:
        modes.append(("environment", True))
    any_bond_ok = False
    for label, trust_env in modes:
        try:
            with MoexClient(trust_env=trust_env) as moex:
                try:
                    moex.probe()
                    print("PASS", label, "ISS index")
                except MarketError as exc:
                    print("FAIL", label, "ISS index:", exc.code)
                    # No duplicate request when the connection itself failed.
                    if exc.code.startswith(("moex_dns", "moex_tls", "moex_connect",
                            "moex_route", "moex_proxy", "moex_network", "moex_timeout",
                            "moex_read", "moex_protocol")):
                        continue
                try:
                    bond = moex.bond(secid, board)
                    print("PASS", label, "bond:", bond["isin"])
                    any_bond_ok = True
                except MarketError as exc:
                    print("FAIL", label, "bond:", exc.code)
        except MarketError as exc:
            print("FAIL", label, "configuration:", exc.code)
    return 0 if any_bond_ok else 1


def main():
    parser = argparse.ArgumentParser(description="M3 market data diagnostic")
    parser.add_argument("--secid", default="SU26238RMFS4")
    parser.add_argument("--board", choices=["TQOB", "TQCB"], default="TQOB")
    parser.add_argument("--network-only", action="store_true", help="Diagnose public ISS connectivity without broker token")
    bcs_mode = parser.add_mutually_exclusive_group()
    bcs_mode.add_argument("--bcs", action="store_true", help="Verify BCS using interactive read-only token input")
    bcs_mode.add_argument("--bcs-from-env", action="store_true", help="Verify BCS using BCS_READ_ONLY_REFRESH_TOKEN")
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
    trust_env = Settings().moex_trust_env
    if args.network_only:
        return network_probe(secid, board, trust_env)
    try:
        moex = MoexClient(trust_env=trust_env)
    except MarketError as exc:
        print("FAIL MOEX configuration:", exc.code)
        return 1
    with moex:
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
    if args.bcs or args.bcs_from_env:
        try:
            if args.bcs_from_env:
                token = os.environ.get("BCS_READ_ONLY_REFRESH_TOKEN", "")
            else:
                if not sys.stdin.isatty():
                    print("Interactive terminal required for BCS.")
                    return 2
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

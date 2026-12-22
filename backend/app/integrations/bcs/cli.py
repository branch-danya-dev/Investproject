"""Local verification only. No token or financial data is persisted."""
import argparse
from getpass import getpass
import json
import sys
import warnings

from app.integrations.bcs.client import BcsReadOnly, BrokerError, recent_period


def main():
    parser = argparse.ArgumentParser(description="BCS read-only connection check")
    parser.add_argument("--days", type=int, default=30)
    parser.add_argument("--details", action="store_true", help="Print private broker data to your local terminal")
    args = parser.parse_args()
    if not 1 <= args.days <= 90:
        parser.error("--days must be between 1 and 90")
    if not sys.stdin.isatty():
        print("Interactive terminal required; never pass a token on the command line.")
        return 2
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error")
            token = getpass("BCS refresh token (read only): ")
    except (EOFError, KeyboardInterrupt, Warning):
        print("Secure input unavailable.")
        return 2
    print("Token input:", "received (hidden)" if token.strip() else "empty")
    def report(stage, exc):
        print(f"FAIL {stage}: {exc.code}" + (f" [{exc.diagnostic}]" if exc.diagnostic else ""))
    failed = False
    try:
        with BcsReadOnly(token) as broker:
            del token
            broker.verify_authorization()
            print("PASS authorization: access token received; read-only client.")
            start, end = recent_period(args.days)
            checks = {
                "limits": broker.limits,
                "portfolio": broker.portfolio,
                "trades": lambda: broker.trades(start, end),
                "operations": lambda: broker.operations(start, end),
            }
            details = {}
            for stage, check in checks.items():
                try:
                    value = check()
                    if stage == "limits":
                        print("PASS limits: position rows =", len(value["depoLimit"]),
                              "; cash rows =", len(value["moneyLimits"]))
                    elif stage == "portfolio":
                        print("PASS portfolio: rows =", len(value), "; valuation schema not yet verified.")
                    elif stage == "trades":
                        print("PASS trades:", len(value.records), "of", value.reported_total,
                              "; pagination complete:", value.complete_pages)
                        if not value.complete_pages:
                            failed = True
                        value = value.records
                    else:
                        label = "PASS" if value.reached_empty_page else "WARN"
                        print(f"{label} operations: rows = {len(value.records)}; pages = {value.pages_checked}; stop = {value.end_reason}")
                        print("Operations: financial semantics and completeness require local reconciliation.")
                        if not value.reached_empty_page:
                            failed = True
                        value = value.records
                    if args.details:
                        details[stage] = value
                except BrokerError as exc:
                    report(stage, exc)
                    failed = True
            if args.details:
                print(json.dumps(details, ensure_ascii=False, indent=2, default=str))
            print("Compare values locally with BCS; never share token or raw account data.")
    except BrokerError as exc:
        report("authorization", exc)
        return 1
    except KeyboardInterrupt:
        print("Cancelled.")
        return 130
    return int(failed)


if __name__ == "__main__":
    raise SystemExit(main())

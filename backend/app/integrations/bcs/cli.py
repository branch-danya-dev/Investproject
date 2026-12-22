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
    try:
        with BcsReadOnly(token) as broker:
            del token
            portfolio = broker.portfolio()
            print("PASS portfolio: received an object; valuation schema not yet verified.")
            limits = broker.limits()
            print("PASS limits: position rows =", len(limits["depoLimit"]),
                  "; cash rows =", len(limits["moneyLimits"]))
            history = broker.trades(*recent_period(args.days))
            print("PASS trades:", len(history.records), "of", history.reported_total,
                  "; pagination complete:", history.complete_pages)
            if args.details:
                print(json.dumps({"portfolio": portfolio, "limits": limits,
                                  "trades": history.records}, ensure_ascii=False, indent=2, default=str))
            print("Non-trading operations: NOT VERIFIED; no request sent.")
            print("Compare values locally with BCS; never share token or raw account data.")
    except BrokerError as exc:
        print("FAIL:", exc.code)
        return 1
    except KeyboardInterrupt:
        print("Cancelled.")
        return 130
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

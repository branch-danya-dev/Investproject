import argparse

from app.config import Settings
from app.db import make_engine
from app.market.sync import Synchronizer


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("command", choices=["sync-registry"])
    args = parser.parse_args()
    settings = Settings()
    engine = make_engine(settings)
    try:
        result = Synchronizer(engine, settings).registry(force=True)
        print("Registry:", result)
        return 0 if result in ("success", "cached") else 1
    finally:
        engine.dispose()


if __name__ == "__main__":
    raise SystemExit(main())

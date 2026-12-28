"""08:00 read-only verification of the complete run and all outstanding session receipts."""

import sys

from .daily_ingest import run


def main() -> int:
    return run(["check"])


if __name__ == "__main__":
    sys.exit(main())

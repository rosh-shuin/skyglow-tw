from __future__ import annotations

import sys

from . import pipeline
from .runner import run


def main() -> int:
    return run("hourly", pipeline.hourly)


if __name__ == "__main__":
    sys.exit(main())

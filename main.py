"""Sandbox entrypoint for predicted-crypto-race-01.

The grader runs this offline twice and expects byte-identical output:
copy the committed bind receipt PREDICTED.json to /output/PREDICTED.json.
Nothing else written here is scored.
"""

import os
import shutil
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))


def main() -> int:
    here = os.path.dirname(os.path.abspath(__file__))
    source = os.path.join(here, "PREDICTED.json")
    if not os.path.isfile(source):
        source = "/bot/PREDICTED.json"
    os.makedirs("/output", exist_ok=True)
    shutil.copyfile(source, "/output/PREDICTED.json")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

"""Sandbox entrypoint for the Nusantara Forex Desk entry.

The make.fun grader runs this file offline, with no secrets and no
network. Its single job is to hand the signed predicted.gg bind file to
the scorer byte for byte, so both verification runs produce identical
output. The live forex strategy lives in bot.py and runs on the
entrant's own machine during the race window; nothing here trades.
"""

import os
import shutil
import sys


def bind_file_path() -> str:
    """Locate PREDICTED.json beside this entrypoint, else under /bot."""
    beside = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                          "PREDICTED.json")
    if os.path.isfile(beside):
        return beside
    mounted = os.path.join("/bot", "PREDICTED.json")
    if os.path.isfile(mounted):
        return mounted
    raise FileNotFoundError(
        "PREDICTED.json not found beside main.py or in /bot")


def main() -> int:
    source = bind_file_path()
    # The scorer reads exactly one file from /output: the bind receipt.
    os.makedirs("/output", exist_ok=True)
    # copyfile moves raw bytes only: no timestamps, no reformatting and
    # no newline translation, which keeps the two grader runs identical.
    shutil.copyfile(source, os.path.join("/output", "PREDICTED.json"))
    return 0


if __name__ == "__main__":
    sys.exit(main())

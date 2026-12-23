"""Run directly with the reviewed CPython 3.12 interpreter and -IBS."""
from pathlib import Path
import os
import sys


def main():
    if (sys.version_info[:3] != (3, 12, 13) or os.name != "nt" or not sys.flags.isolated
            or not sys.flags.no_site or not sys.dont_write_bytecode):
        raise SystemExit("Use the reviewed Windows launcher with CPython 3.12.13.")
    source = Path(__file__).resolve().parents[2]
    sys.path.insert(0, str(source))
    from tools.personal.desktop import run
    run(source)


if __name__ == "__main__":
    main()

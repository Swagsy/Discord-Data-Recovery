"""Entry point of the windowed program: opens the window unless arguments are given."""
import sys

from discord_data_recovery.cli import main

if __name__ == "__main__":
    sys.exit(main(sys.argv[1:] or ["gui"]))

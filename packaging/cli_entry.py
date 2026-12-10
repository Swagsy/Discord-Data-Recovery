"""Entry point of the console program."""
import sys

from discord_data_recovery.cli import main

if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

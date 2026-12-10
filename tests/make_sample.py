"""Write a small synthetic Discord profile (no real data) to try the tool or smoke test a build.

    python tests/make_sample.py sample_profile
"""
import pathlib
import sys

import fixtures as fx

if __name__ == "__main__":
    root = pathlib.Path(sys.argv[1] if len(sys.argv) > 1 else "sample_profile")
    fx.local_storage_dir(root / "Local Storage" / "leveldb")
    fx.simple_cache_dir(root / "Cache" / "Cache_Data")
    fx.chromium_history(root / "History")
    print(f"Sample profile written to {root}")

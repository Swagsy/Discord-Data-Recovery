"""Discord Data Recovery.

Recover guild names, group DM names, friend IDs, cached images, cached messages
and more from the files Discord (and Vencord) leave behind on your device.
"""

import pathlib
import sys

__version__ = "1.0.1"

# The Chromium storage parsers are bundled in ``_vendor`` (MIT licensed, see the
# LICENSE files in that folder). Put them on the import path so that their own
# absolute imports resolve.
_VENDOR = str(pathlib.Path(__file__).resolve().parent / "_vendor")
if _VENDOR not in sys.path:
    sys.path.insert(0, _VENDOR)

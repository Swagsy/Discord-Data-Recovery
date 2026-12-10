# Third party notices

## Bundled source (`discord_data_recovery/_vendor`)

| Project | Version / commit | License | Copyright |
| --- | --- | --- | --- |
| [ccl_chromium_reader](https://github.com/cclgroupltd/ccl_chromium_reader) | 0.4.0, commit 59b5aff | MIT | CCL Forensics |
| [ccl_simplesnappy](https://github.com/cclgroupltd/ccl_simplesnappy) | 0.4, commit 3d08523 | MIT | CCL Forensics |

Only the modules this project needs are included. The files are unmodified, except that the package
`__init__.py` files are replaced: upstream's `ccl_chromium_reader/__init__.py` imports its whole profile folder stack
(which needs extra dependencies) and upstream's `ccl_simplesnappy/__init__.py` is empty although the LevelDB reader calls
`ccl_simplesnappy.decompress`, so the replacement exports it. The full license texts are in
`discord_data_recovery/_vendor/LICENSE.ccl_chromium_reader` and `LICENSE.ccl_simplesnappy`.

## Python dependencies (installed, not bundled in the source tree)

- [py7zr](https://github.com/miurahr/py7zr), LGPL-2.1-or-later: reads `.7z` archives
- [Brotli](https://github.com/google/brotli), MIT: decodes cached `br` responses
- [zstandard](https://github.com/indygreg/python-zstandard), BSD-3-Clause: decodes cached `zstd` responses

The prebuilt executables are made with [PyInstaller](https://pyinstaller.org) and include these packages.

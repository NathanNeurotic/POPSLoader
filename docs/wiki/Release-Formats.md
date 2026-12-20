# POPSLoader Release Formats and Verification

## Development all-in-one ZIP

`PS1_POPSLOADER-<version>.zip` (named `PS1_POPSLOADER.zip` up to the 1.4.0 release) contains these three device-root trees: `APPS/`, `POPS/`, and `EMBER/`, plus a standalone `PS1_POPSLOADER.psu` inside the ZIP. `POPS/` copies the complete pinned RiptOPL support-file set, and `EMBER/` copies the pinned **unmodified** `ship/EMBER/` tree from RiptOPL, including its licence and a non-playable example game-folder layout. All other scripts, drivers and legacy assets must retain their upstream attribution. A missing source component is a packaging failure, not a reason to silently omit it.

`APPS/PS1_POPSLOADER/` contains **exactly**:

| Direct file | Purpose |
| --- | --- |
| `POPSLOADER.ELF` | Launcher executable |
| `POPSTARTER.ELF` | Companion launcher |
| `icon.sys` | PS2 save/browser metadata |
| `list.icn` | Main icon |
| `copy.icn` | Copy icon |
| `del.icn` | Delete icon |
| `title.cfg` | Launcher metadata |
| `APPINFO.PBT` | Application information |

No other files are put into that eight-file application directory.

## Flat memory-card PSU

`PS1_POPSLOADER.psu` uses the PS2 save-directory header **PS1_POPSLOADER**, plus the eight direct files above. There is **no nested `PS1_POPSLOADER/` folder** in the PSU. The PSU contains neither `POPS/` nor `EMBER/`; those are installed separately on your storage device. The package writer preserves RiptOPL-compatible PSU entry layout, timestamps and padding, and rejects data that would exceed an 8 MiB memory-card image.

CI verifies the PSU files against `APPS/PS1_POPSLOADER/` **byte-for-byte**, using both the Python parser and RiptOPL's preserved PSUManager C++ reader. It also checks the full ZIP, required Ember licence, pinned POPS files, byte-for-byte RiptOPL Ember source files, and accidental BIOS inclusion. The pin is synchronized on dev by Ember Watch and promoted with official releases; a later RiptOPL change does not invalidate a previously tested revision. Passing those checks does not prove the games launch or saves work on hardware.

## Other release assets

Official and rolling releases also publish the bare `POPSLOADER.ELF` and a `SHA256SUMS.txt` listing the SHA-256 of the ZIP, the PSU and the ELF. **Settings → About → Check for Updates** (1.4.5 and later) downloads exactly these two: it fetches `POPSLOADER.ELF` and refuses it unless it matches `SHA256SUMS.txt`. Official releases add `BUILD-MANIFEST.txt` (POPSLoader source commit, CI run, build image, pinned RiptOPL Ember source commit and bundled Ember digest).

## Channels and compatibility

- **Stable 1.4.5:** the current official release adds Check for Updates, a Date and Time setting with Set from Internet and the #605 BDMA driver fix (not tested on a PS2), on top of 1.4.4's disc icon warning and Slovak corrections and 1.4.3's Slovak translation, long text that fits in every language and finished Brazilian Portuguese, and includes Okeanos UDPFS Assault 1.0.1 (not yet confirmed on a real PS2), an experimental i.Link page (hidden by default, hardware-untested) and localization fixes. Console UDPFS/Ember/i.Link acceptance remains pending.
- **Stable 1.2.3 (historical):** that official package remains unchanged. New eight-file directory / PSU expectations must **not** be retroactively applied to it.
- **Rolling development:** PR #600 is merged into `dev`; `PS1_POPSLOADER-<version>.zip` and [PS1_POPSLOADER.psu](https://github.com/NathanNeurotic/POPSLoader/releases/download/rolling-release/PS1_POPSLOADER.psu) are published as separate assets on the [rolling release](https://github.com/NathanNeurotic/POPSLoader/releases/tag/rolling-release), alongside the traditional combined bundle `POPSLOADER-rolling-release-<version>.zip`. Every ZIP name ends with the build version (`POPSLDR_VER` plus the commit count, for example `v1.4.5-1250`), which the release notes also state at the top; the ELF, PSU and `SHA256SUMS.txt` keep fixed names.
- **Official future release:** publish only from a separately reviewed, version-stamped source after compatibility disclosures and release gates are satisfied.

[View GitHub releases](https://github.com/NathanNeurotic/POPSLoader/releases) · [QA matrix](../../QA_REGRESSION_MATRIX.md)

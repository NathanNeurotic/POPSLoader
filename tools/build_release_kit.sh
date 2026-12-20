#!/bin/sh
set -eu
# Pin the reference install assets so POPS and EMBER cannot change
# unexpectedly when their source repositories update. POPS is pinned separately.
# Ember is sourced only from RiptOPL's verified ship/EMBER tree; Ember Watch
# advances this exact source commit when that tree changes.
# dfa28822 = Open-PS2-Loader #1241: ships the current i.LINK driver (usbhdfsd.irx.ilink,
# 27,769 B); the previous pin (ebb62e1d) shipped the older 21,609 B build.
RIPTOPL_SHA=dfa28822d324ae23b653a2a7585815eaac0cb671
RIPTOPL_EMBER_REPO=NathanNeurotic/RiptOPL
RIPTOPL_EMBER_SHA=29bd6c6cec3832e76b1cee6e0ae004f2e9c96293
KIT_TMP=$(mktemp -d)
export KIT_TMP
trap 'rm -rf "$KIT_TMP"' EXIT
git clone --quiet --filter=blob:none --no-checkout \
  https://github.com/NathanNeurotic/Open-PS2-Loader.git "$KIT_TMP/riptopl-kit"
git -C "$KIT_TMP/riptopl-kit" checkout --quiet "$RIPTOPL_SHA" -- POPS Example/APP_RIPTOPL-OFFICIALROLLING-VERSION.ZIP/POPS .github/scripts/verify_psu_with_psumanager.cpp third_party/PSUManager/src/core
git clone --quiet --filter=blob:none --single-branch --branch rebuild/main --no-checkout \
  "https://github.com/$RIPTOPL_EMBER_REPO.git" "$KIT_TMP/riptopl-ember"
# Build the exact pin even if RiptOPL has since updated: retries remain reproducible.
git -C "$KIT_TMP/riptopl-ember" checkout --quiet "$RIPTOPL_EMBER_SHA" -- ship/EMBER
rm -rf dist_root POPSLOADER.zip PS1_POPSLOADER.psu
mkdir -p dist_root/APPS/PS1_POPSLOADER dist_root/POPS dist_root/EMBER/games/ExampleGame
test -s bin/POPSLOADER.ELF
test -s bin/POPSLDR/POPSTARTER.ELF
cp bin/POPSLOADER.ELF dist_root/APPS/PS1_POPSLOADER/POPSLOADER.ELF
for f in POPSTARTER.ELF icon.sys list.icn copy.icn del.icn title.cfg APPINFO.PBT; do
  test -s "bin/POPSLDR/$f"
  cp "bin/POPSLDR/$f" "dist_root/APPS/PS1_POPSLOADER/$f"
done
cp third_party/mbedtls/LICENSE dist_root/LICENSE-MBEDTLS.txt
cp -a "$KIT_TMP/riptopl-kit/POPS/." dist_root/POPS/
cp -a "$KIT_TMP/riptopl-ember/ship/EMBER/." dist_root/EMBER/
for f in CHEATS.TXT IGR_BG.TM2 IGR_NO.TM2 IGR_YES.TM2 POPSTARTER.KELF TROJAN_7.BIN; do
  test -s "$KIT_TMP/riptopl-kit/Example/APP_RIPTOPL-OFFICIALROLLING-VERSION.ZIP/POPS/$f"
  cp "$KIT_TMP/riptopl-kit/Example/APP_RIPTOPL-OFFICIALROLLING-VERSION.ZIP/POPS/$f" "dist_root/POPS/$f"
done
# Fail closed if any reference POPS or Ember component was lost or changed.
# Only the deliberately added ExampleGame placeholder may differ from source.
python3 - <<'PY'
import os
from pathlib import Path
for part, source in (('POPS', 'riptopl-kit/POPS'), ('EMBER', 'riptopl-ember/ship/EMBER')):
    original = Path(os.environ['KIT_TMP']) / source
    package = Path('dist_root') / part
    files = [p for p in original.rglob('*') if p.is_file()]
    if not files:
        raise SystemExit(f"Empty pinned RiptOPL {part} source")
    for path in files:
        target = package / path.relative_to(original)
        if not target.is_file() or target.read_bytes() != path.read_bytes():
            raise SystemExit(f"Missing or modified reference payload: {path}")
    print(f"{part}: verified {len(files)} pinned RiptOPL files")
PY
# Fail closed if the i.LINK driver pair is not the pinned build (a stale pin ships the old driver).
echo "9cd849ea7f06d72f3ee6015032dfd91d6fcb1332e87d5acde306cb42b5d4313d  dist_root/POPS/usbhdfsd.irx.ilink" | sha256sum -c -
echo "5ea4818ba1cf5207f6d7cadb4c13b5afa88c37c260750c21155b079a8c18f369  dist_root/POPS/usbd.irx.ilink" | sha256sum -c -
# The launcher embeds the same pair for its experimental i.Link BDMA mode: they must not drift.
cmp bin/POPSLDR/usbd.irx.ilink dist_root/POPS/usbd.irx.ilink
cmp bin/POPSLDR/usbhdfsd.irx.ilink dist_root/POPS/usbhdfsd.irx.ilink
# Replace the historical reference bundle's Alpha UDPFS payload and notices.
# The existing .udpfs suffix now always means the full-network UDPFS Assault (1.0.1, 2026-11-08) release.
cp bin/POPSLDR/usbd.irx.udpfs bin/POPSLDR/usbhdfsd.irx.udpfs dist_root/POPS/
rm -rf dist_root/POPS/UDPFS-NOTICES
mkdir -p dist_root/POPS/UDPFS-NOTICES
cp docs/third_party/okeanos_udpfs/* dist_root/POPS/UDPFS-NOTICES/
cp docs/UDPFS_BDMA.md dist_root/POPS/UDPFS_BDMA.md
# Okeanos 1.0.1 option file, shipped inert (the driver reads only a file named PATHMAP.INI
# in mc?:/POPSTARTER/); every option is off in it, matching the driver defaults.
cp docs/third_party/okeanos_udpfs/PATHMAP.INI.example dist_root/POPS/PATHMAP.INI.example
# Okeanos's current directory-list choices stay inert until one is copied to DISCS_DIR.TXT
# and DISCS_DIR=1 is enabled in PATHMAP.INI.
cp docs/third_party/okeanos_dir_lists/DISCS_DIR.MULTI.TXT dist_root/POPS/DISCS_DIR.MULTI.TXT.example
cp docs/third_party/okeanos_dir_lists/DISCS_DIR.ALL.TXT dist_root/POPS/DISCS_DIR.ALL.TXT.example
mkdir -p dist_root/POPS/DISCS_DIR-NOTICES
cp docs/third_party/okeanos_dir_lists/LICENSE docs/third_party/okeanos_dir_lists/UPSTREAM-README.md docs/third_party/okeanos_dir_lists/PROVENANCE.json dist_root/POPS/DISCS_DIR-NOTICES/
# The reference bundle's example server IP must never become active MC config.
# Preserve it as an explicit opt-in example; unedited kits use discovery.
mv dist_root/POPS/UDPFSCONFIG.DAT dist_root/POPS/UDPFSCONFIG.DAT.example

test -s dist_root/EMBER/ember.elf
test -s dist_root/EMBER/LICENSE.txt
test -s "dist_root/EMBER/Ember Official Webpage.url"
python3 - <<'PY'
import pathlib, struct
core = pathlib.Path("dist_root/EMBER/ember.elf").read_bytes()
if not (65536 <= len(core) <= 16 * 1024 * 1024) or core[:6] != b'\x7fELF\x01\x01' or struct.unpack_from('<H', core, 18)[0] != 8:
    raise SystemExit("Invalid RiptOPL Ember ELF")
PY
test ! -e dist_root/EMBER/LICENSE-BETA.txt
test ! -e dist_root/EMBER/bios.bin
# Never accidentally distribute user-owned BIOS dumps anywhere in the kit.
if find dist_root -type f -iname 'bios.bin' | grep -q .; then
  echo 'ERROR: BIOS file found in distribution' >&2
  exit 1
fi
# ExampleGame.bin is deliberately empty: a game-image placement
# illustration, not copyrighted content or a bootable PS1 game.
printf 'FILE "ExampleGame.bin" BINARY\n  TRACK 01 MODE2/2352\n    INDEX 01 00:00:00\n' > dist_root/EMBER/games/ExampleGame/ExampleGame.cue
: > dist_root/EMBER/games/ExampleGame/ExampleGame.bin
python3 tools/package_psu.py build dist_root/APPS/PS1_POPSLOADER dist_root/PS1_POPSLOADER.psu
# Independent cross-check with RiptOPL's original PSUManager C++ reader:
# reject malformed archives, nested files, extra entries and content drift.
g++ -std=c++17 -O2 "$KIT_TMP/riptopl-kit/.github/scripts/verify_psu_with_psumanager.cpp" \
  "$KIT_TMP/riptopl-kit/third_party/PSUManager/src/core/PsuArchive.cpp" \
  "$KIT_TMP/riptopl-kit/third_party/PSUManager/src/core/PsuDate.cpp" \
  -o "$KIT_TMP/popsloader-verify-psu"
"$KIT_TMP/popsloader-verify-psu" dist_root/PS1_POPSLOADER.psu dist_root/APPS/PS1_POPSLOADER
cp dist_root/PS1_POPSLOADER.psu PS1_POPSLOADER.psu
(cd dist_root && find APPS POPS EMBER -type f | LC_ALL=C sort | zip -X -9 ../POPSLOADER.zip -@ >/dev/null)
(cd dist_root && zip -X -9 ../POPSLOADER.zip PS1_POPSLOADER.psu LICENSE-MBEDTLS.txt >/dev/null)

python3 tools/test_udpfs_integration.py POPSLOADER.zip

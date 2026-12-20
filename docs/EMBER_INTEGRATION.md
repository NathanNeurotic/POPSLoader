# Ember PS1 core in POPSLoader — development integration

**Status: in development, host and physical-PS2 verification required.**
This is adapted from [RiptOPL's Ember integration](https://github.com/NathanNeurotic/RiptOPL/blob/rebuild/main/docs/EMBER-INTEGRATION-PLAN.md) and [Gageformer's Ember](https://github.com/Gageformer/Ember).
Ember is a second PS1 emulator alongside POPStarter, *not* a VCD decoder.
POPSLoader never bundles a console BIOS.

## Development release package (PR #600)

The new installable `PS1_POPSLOADER.zip` has `APPS/PS1_POPSLOADER/` with **exactly eight** files: `POPSLOADER.ELF`, `POPSTARTER.ELF`, `icon.sys`, `list.icn`, `copy.icn`, `del.icn`, `title.cfg`, and `APPINFO.PBT`. `POPS/` is populated from a pinned RiptOPL source revision, including its POPStarter versions and device modules; `EMBER/` is populated from a separately pinned RiptOPL Ember revision. The ZIP also carries `PS1_POPSLOADER.psu`.

The standalone `PS1_POPSLOADER.psu` is a PS2 memory-card save with save-directory **header** `PS1_POPSLOADER` and only the eight files immediately below that header. There is no nested folder in the PSU; its contents are verified byte-for-byte against `APPS/PS1_POPSLOADER/`. Import the PSU to a memory card, or copy the application directory manually; deploy `POPS/` and `EMBER/` to the storage-device root independently.

`EMBER/games/ExampleGame/ExampleGame.cue` and `ExampleGame.bin` illustrate the expected filenames. **ExampleGame.bin is intentionally empty and not playable.** Remove the example or replace it with your own legal disc image; do not mistake it for test media. Add your own BIOS and games separately. The [Ember](https://github.com/Gageformer/Ember) core is redistributed **unmodified** with `EMBER/LICENSE.txt` and its official-project link, under [Gageformer](https://github.com/Gageformer)'s beta distribution conditions; no console BIOS is supplied.

The [Ember Watch](../.github/workflows/ember-watch.yml) follows RiptOPL's verified `ship/EMBER/` tree on `rebuild/main`; RiptOPL is responsible for syncing that bundle with Gageformer's upstream project. POPSLoader advances only its pinned RiptOPL commit on `dev` when the Ember tree changes, leaving the tested POPS pin fixed and dispatching a rolling build. The watcher validates the MIPS ELF, required licence and source tree; it does not independently query or reject Gageformer's latest release. Builds and official releases use the exact tested RiptOPL pin even if upstream advances, so retries remain reproducible. Promote the updated `dev` pin when preparing the next official release.

## Device roots and library

The PS1 game page appends Ember titles from the **same current device**
as the VCD list. Ember root scanning handles USB (including multiple
independent drives), MX4SIO, MMCE, internal exFAT/ATA, network SMB and
UDPFS Files where their corresponding mounts exist. It does not reinterpret
a UDPFS source as USB. APA/PFS HDD `__.EMBER` and `__.EMBER0` through
`__.EMBER9` partitions now have a separate scanner and a writable PFS
mount preserved across the keep-IOP handoff. This path is **host-tested
only**; real console write-through, controller recovery and VMC behavior
remain unverified. An **experimental i.Link page** now lists and launches Ember
games from `ilink0:/EMBER/` (hidden by default; show it under Settings > Device
List). It loads `iLinkman.irx` and `IEEE1394_bd_mini.irx` from ps2sdk on first
entry, the same recipe RiptOPL uses, and relies on Ember never resetting the IOP.
It is **hardware-untested and cannot be run in PCSX2**. The same page also lists
POPSTARTER titles, launched through the experimental BDMA Mode "i.Link" (RiptOPL's
i.LINK driver pair), which is unproven. Do not claim full device parity.

The launch helper reads `ember.elf` with `rom0:LOADFILE` first. LOADFILE cannot
open `udpfs:` or `mmce0:`/`mmce1:` (only iomanX knows them) and fails when the
IOP has no free 64 KiB block, so the helper then reads the ELF through fileXio,
as RiptOPL's loader does. Before this, Ember on those devices stopped at a black
screen.

```text
<mounted-device-root>/
  POPS/
    Game.VCD
  ART/
    Game_COV.png             # VCD art by filename
    Game_ICO.png
    Ember Folder_COV.png     # Ember art by FOLDER name
    Ember Folder_ICO.png
  EMBER/
    ember.elf               # unmodified Ember core from the pinned RiptOPL ship/EMBER tree; licence included
    bios.bin                # user-owned 512 KiB PlayStation BIOS
    settings.txt            # optional native global settings
    games/
      Ember Folder/
        disc.cue
        track.bin
        settings.txt        # optional native per-game overrides
        MC1.vmc MC2.vmc     # Ember writes its own virtual cards here
```

Only immediate child directories of `EMBER/games/` that contain a
top-level `.cue`, `.exe` or `.bin` image are listed. Direct loose images,
empty directories and invalid folder names are ignored because their VMC
path would not be reliable. Both cores can appear on one PS1 list;
entries are marked `[Ember]`.

## Launch behavior

An Ember game uses a keep-IOP handoff: `ember.elf` remains on the
current mounted root, `argv[0]` is its full filesystem path and
`argv[1]` is the **bare directory name**, with no slash, colon or
leading `..`. The game and emulator must be accessible from Ember's
inherited mounts. POPSTARTER's launch selector/IOP reset/BDMA are
**not used** for Ember games.

Launch checks for `ember.elf`, a 512 KiB `bios.bin`, and an image in
the game folder. Failed setting writes on a read-only network mount are
warned about; they do not block an otherwise launchable title.

## Native Beta 2 settings

| Key | Global settings | Per-game override |
| --- | --- | --- |
| `display` | 240, 480 (480i), 480p | Not supported |
| `timing` | auto, ntsc, pal | Default (inherit), auto, ntsc, pal |
| `dither` | on, off | Default (inherit), on, off |
| `shading` | 15, 24 (experimental) | Default (inherit), 15, 24 |
| `controller` | auto, analog, d2a | Default (inherit), auto, analog, d2a |

Settings > Ember PS1 Core contains the global rows.
**Unchanged** means POPSLoader will leave a hand-written native key alone;
**Default** removes a previously managed native key. An explicit value
manages only that key, preserving comments and unknown lines.

On an Ember game-list row, press **L2** to edit four per-game overrides.
Default removes the key so the Ember global value applies. Display
is intentionally global-only. Unlike POPSTARTER, Ember creates writable
memory cards beside each title inside `EMBER/games/<name>/`.

## Release gating

Host regression tests pin directory enumeration, per-device identity,
name-derived artwork, settings preservation, and keep-IOP argv.
Native PS2 build success **does not** establish console compatibility.
Hardware verification must include: one/two USB drives, MX4SIO,
MMCE, ATA exFAT, SMB, UDPFS Files, controller input after handoff,
CUE/BIN launching, virtual-card writes, per-game/global setting
persistence, and preserving prior POPSTARTER/UDPFS behavior.
APA/PFS code is implemented but requires physical console verification.
**i.Link is experimental and untested** (Ember games and POPSTARTER titles; see above). POPSTARTER
over i.Link is experimental and unproven. Do not claim i.Link parity until it is
confirmed on a console.
APA/PFS is implemented but still requires physical-console verification.

Credits: [Gageformer](https://github.com/Gageformer) for [Ember](https://github.com/Gageformer/Ember), RiptOPL/Open-PS2-Loader and
contributors for the device scanning/settings model; [RiptOPL](https://github.com/NathanNeurotic/RiptOPL)'s
source and third-party Ember licensing apply independently.

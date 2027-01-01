# POPS UDPFS / UDPFS Assault

POPSLoader 1.4.0 replaces USB-first [BDM-UDPFS Assault](https://github.com/Okeanos86/BDMAssault/releases) Alpha with
[Okeanos UDPFS Assault 1.0.0](https://github.com/Okeanos86/BDMAssault/releases/tag/1.0.0).
After 1.4.0 the driver moves to [Okeanos](https://github.com/Okeanos86)'s [UDPFS Assault 1.0.1](https://github.com/Okeanos86/BDMAssault/releases/tag/1.0.1)
(2026-11-08, replacing the 2026-10-28 TEST pre-release): the same network read/write driver, plus BIN/CUE games and the
optional `PATHMAP.INI` per-game folder options (below).
USB is no longer required. The `UDPFS` settings key and `.udpfs` asset names are
retained for upgrades; they now select the full network read/write driver.
The old USB-first mode is removed. Physical-console status is
**Unknown (verify on hardware)**; see [the QA ledger](../QA_REGRESSION_MATRIX.md).

## Setup

1. Run `udpfsd` without `-ro`, or `udpfs_server.py` without `--read-only`, on
   the same subnet as the PS2. The server must permit writes for VMC saving.
2. Put the complete POPS runtime files under the server's shared root:
   `POPS/POPS_IOX.PAK`, `POPS/<game>.VCD`, the corresponding VMC directories,
   and optional patches, cheats and IGR artwork. Filenames are case sensitive
   on Linux, and the `.VCD` extension must be uppercase. Existing USB saves
   are not automatically migrated; copy backups deliberately before use.
3. Keep `POPSTARTER.ELF` on persistent local storage, such as a memory card.
   Set **POPSTARTER Path** if needed. The temporary menu `udpfs:` mount is
   discarded when POPStarter resets the IOP, so it cannot supply that ELF.
4. In **Settings > SMB / Network**, disable DHCP and set the console's
   static PS2 IP, contiguous netmask and optional gateway, or leave any of those
   three fields blank to fall back to `mc0:/SYS-CONF/IPCONFIG.DAT` (then
   `mc1:`), matching NHDDL. A blank menu gateway inherits the gateway from that
   shared file when present, and defaults to `0.0.0.0` only if it remains blank
   after fallback. The server must be on the same subnet; the runtime does not
   route through the gateway.
5. Enable the **POPSTARTER Folder** on a memory card. Select
   **Ethernet > UDPFS**, then a game. POPSLoader installs the embedded released
   pair into `mc?:/POPSTARTER/usbd.irx` and `usbhdfsd.irx` before handoff,
   independently of Adaptive BDMA. **BDMA Mode > UDPFS (network R/W)** also
   installs this pair. No USB-first option remains.

**BIN/CUE games.** A game can also be `POPS/<game>.cue` (or `.CUE`) plus the `.bin`
file(s) it names, in the same server folder. POPSLoader lists it as `<game>.VCD`, once,
and the driver presents it to POPStarter as that VCD, built on the fly; a real `.VCD`
with the same name always wins. One `.bin` per disc or one per track (Redump) both work.
Upstream limits: track 1 must be MODE2/2352, no PREGAP/POSTGAP, every track needs
INDEX 01, `.bin` sizes must be multiples of 2352, cue sheets up to 16 KiB and 99 tracks,
images under 4 GiB. The driver uses about 46 KB more IOP RAM than 1.0.0 and opens each
`.bin` once at start. The Retro GEM ID is not read from a cue game.

**Per-game folders and widescreen cheats (`PATHMAP.INI`).** Optional file
`mc0:/POPSTARTER/PATHMAP.INI` (the kit ships an inert, all-off `POPS/PATHMAP.INI.example`; copy it there to use it), then `mc1:`, at most 512 bytes, `KEY=VALUE` lines, only the
value `1` turns an option on. POPSLoader neither creates nor edits it; the driver reads it:
`GAMEID_DIR=1` names a game's folder (VMC, cheats, patches) after its game ID, e.g.
`POPS/SLUS_011.56/`; `DISCS_DIR=1` takes the folder from the ID's line in the server's
`POPS/DISCS_DIR.TXT` (`ID=Folder`) so all discs of a game share one folder (it wins over
`GAMEID_DIR`); `CHEATS_WS=1` reads `CHEATS_WS.TXT` in place of `CHEATS.TXT`. The `.VCD` itself
never moves, so POPSLoader's game list is unchanged. Details:
[the mirrored upstream configuration notes](third_party/okeanos_udpfs/README_CONFIG.txt).
It is not available in the Ember build; Ember keeps its own `.cue`/`.bin` handling. The upstream release page lists `PATHMAP.INI` as not supported in the Ember build, so its options have no effect there (the mirrored notes' Ember paragraph describes the card read only).

**Choosing a `DISCS_DIR` list.** The kit ships Okeanos's current multi-disc-only list as `POPS/DISCS_DIR.MULTI.TXT.example` and all-games list as `POPS/DISCS_DIR.ALL.TXT.example`. To use one, copy it to `POPS/DISCS_DIR.TXT` on the server, remove the other example if desired, and enable `DISCS_DIR=1` in `PATHMAP.INI`. The multi-disc list groups only titles with multiple discs; the all-games list also maps single-disc titles. Neither example is read under its shipped filename, and no active `DISCS_DIR.TXT` is included. Source revision, hashes, upstream instructions and the CC BY-SA 4.0 license are in `POPS/DISCS_DIR-NOTICES/`.

**Saves and `PATHMAP.INI`.** Enabling `GAMEID_DIR` or `DISCS_DIR`, or changing a mapping, makes the driver look for a game's VMC and other files in the mapped folder; existing files stay in the old folder, so the game starts without those saves until you move them. Move the game's files first. If the server does not answer the `DISCS_DIR` list lookup, the driver falls back to another folder for that launch, so a game can start with empty memory cards: retry before saving, and check both folders before moving VMCs. Back up each disc folder and the destination folder first. If VMC filenames conflict, choose which files to copy into the shared folder and keep the other copies in the backup.
POPSLoader's "delete the POPSTARTER folder" action removes `mc?:/POPSTARTER` recursively,
which includes a `PATHMAP.INI` you placed there. The 1.0.1 module is about 11 KB larger than
the TEST build (51,029 B to 61,949 B); IOP fit on hardware is NOT verified.

Every runtime `mass:` operation goes to the server, including dependency reads
and VMC writes. The `XX.<game>.ELF` mass selector remains correct: `mass:` is the
namespace supplied by the network driver after POPStarter's IOP reset.
The menu filesystem remains read-only and uses its existing transport modules.
Ember retains its existing inherited-network handoff; this POPStarter update
does not replace Ember's backend.

## Configuration and upgrades

The released runtime searches **each file independently**, first
`mc0:/SYS-CONF/`, then `mc1:/SYS-CONF/`:

| File | Content | POPSLoader behavior |
|---|---|---|
| `IPCONFIG.DAT` | `PS2_IP NETMASK [GATEWAY]` | Preserve the effective MC file; blank menu PS2 IP, netmask or gateway fields fall back to it (mc0 then mc1, matching NHDDL). Create a missing file from explicit static settings. Cancel launch if an existing address or mask disagrees. |
| `UDPFSCONFIG.DAT` | Server IPv4 address | Preserve any existing MC file. If absent from both cards, copy optional `udpfs:/POPS/UDPFSCONFIG.DAT`; otherwise use upstream broadcast discovery. |

The installation kit ships `UDPFSCONFIG.DAT.example`, which is ignored by the
loader. To pin a server, edit the address and rename it to `UDPFSCONFIG.DAT`
in the server's `POPS/` folder. An unedited kit uses broadcast discovery.
When upgrading a server folder populated from an older kit, remove an unedited
active `UDPFSCONFIG.DAT` example (often `192.168.1.11`) if you want discovery;
existing MC configurations still take precedence.

New files go to `SYS-CONF` on the card selected for the POPSTARTER pack.
Writes are checked by readback. A verified `.pldr-pending` journal is written before creating each configuration.
If verification or cleanup fails, that journal survives a restart and prevents
the incomplete file from being accepted as user configuration. Recovery checks
both cards before applying configuration precedence; malformed journals block
launch rather than authorize file deletion. Configuration is checked even when the driver
pair is already equipped. Both optional runtime config files must fit within
upstream's 120-byte limit. An empty or oversized server source file is rejected;
remove that optional source file to use discovery.

Old USB `POPS/IPCONFIG.DAT` and `POPS/UDPFSCONFIG.DAT` are no longer read or written
by this integration. Move a custom server address to MC `SYS-CONF` or the server
`POPS/UDPFSCONFIG.DAT` source. Existing MC files take precedence and are never
silently overwritten, including MC1 files when MC0 is also present.

A saved `BDMA=UDPFS` remains valid. The equipped check compares both installed
files with the embedded release bytes, so a 1.0.0 or old Alpha pair, damaged driver,
or stale marker triggers restaging before launch. Settings apply uses the embedded pair as well, so an old external Alpha override
cannot reinstall the removed backend. Release kits replace the
historical reference bundle's UDPFS files and notices with this same pair.
[Provenance and SHA-256 hashes](third_party/okeanos_udpfs/PROVENANCE.json),
[upstream instructions with local link corrections](third_party/okeanos_udpfs/UPSTREAM-README.md)
and [configuration details](third_party/okeanos_udpfs/README_CONFIG.txt) accompany it.

## Limits and validation

SMBv1 and the UDPFS menu stack cannot share the network adapter. Restart
POPSLoader before switching protocols after connection. Press **R1** to rescan.

UDPFS has no port, share, user or password to set. The menu and the game driver
both use UDP port 62966, fixed on both sides, and find the server by broadcast on
the PS2's subnet. Only the PS2 IP, netmask and gateway in **Settings > SMB /
Network** apply to UDPFS (any blank field falls back to `mc0:` then
`mc1:/SYS-CONF/IPCONFIG.DAT` when DHCP is off, and a gateway that remains blank
after fallback defaults to `0.0.0.0`); Server IP, Port, Share, User, Password
and **SMB Modules** are for SMB only.

Opening UDPFS waits for the network link, then looks for the server, and keeps
looking in the background. If the server has not answered, the page opens empty
with "UDPFS server unavailable"; start or check the server and press **R1**.
"No .VCD games found" means the server answered but the scan listed no games:
the `POPS` folder may be empty, all its games hidden, or the folder unreadable
on the server. Check that folder and its permissions, and any hidden games. On Windows, PS2 Servers' **Allow through
firewall** button adds the rules the broadcast needs; its log prints
`DISCOVERY received -- console found this server` when the console reaches it.
Upstream does not support `rename` or files of 4 GiB or larger.

Keep VMC backups. The upstream driver retries interrupted writes for roughly
10 seconds; a longer interruption can leave a file incomplete. Network writes
are not atomic. Console acceptance must cover cold and repeated no-USB launch,
controller input, real VMC save/reload, missing/read-only server behavior,
reconnection, MC0/MC1 configuration and SMB regression. Host tests and a target
build cannot establish those outcomes.

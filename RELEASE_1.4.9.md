# POPSLoader 1.4.9

This release adds a dedicated IPv4 address editor, `SYS-CONF/IPCONFIG.DAT` fallback, on-screen keyboard navigation and responsiveness fixes, in-place memory-card pack installs, and Slovak translation and toast improvements.

## Changes

- **Network address entry and `IPCONFIG.DAT` fallback (#691):** **PS2 IP**, **Netmask**, **Gateway**, and IPv4 **Server IP** now open a four-octet editor (Left/Right select, Up/Down +/-1 with accelerating hold repeat, L1/R1 -10/+10, valid subnet-mask stepping on Netmask, Square clears to blank). Leaving PS2 IP, Netmask, or Gateway blank with DHCP off now falls back individually to `mc0:` then `mc1:/SYS-CONF/IPCONFIG.DAT` (matching NHDDL) across UDPFS, SMB, the updater/clock sync, POPStarter launch checks, and Settings display, and a gateway left blank after fallback defaults to `0.0.0.0` for UDPFS.
- **On-screen keyboard fixes (#691):** Up/Down moves to the nearest key by horizontal center with a sticky column anchor, layout geometry and colors are cached, Settings rows underneath open editors are skipped, mid-frame taps are latched via `UI.Pad.Poll()`, and Left/Right repeat when held inside editors.
- **Memory-card installs and Settings navigation (#679):** BDMA and SMB module installs write in place with a pre-write free-space check and failure rollback; Settings groups start closed and open only on Right or Cross.
- **Slovak follow-up and error toasts (#605, #680):** Slovak keyboard `DEL` now reads `MAŽ`, 33 returned Slovak strings are included, error and warning notifications hold at full strength for about 6 seconds before fading, and `docs/translations/slovak-remaining.xlsx` is refreshed (18 remaining rows).
- **Ember bundle and release tooling (#688, #689):** updated the pinned RiptOPL `ship/EMBER/` source (`da256a58`) and hardened reproducible release retries.

Everything from [1.4.8](https://github.com/NathanNeurotic/POPSLoader/releases/tag/1.4.8) is included, with Ember sourced from the pinned RiptOPL `ship/EMBER/` tree. 1.4.5 and later can install this release from **Settings, About, Check for Updates**.

## Installation

Use `PS1_POPSLOADER-1.4.9.zip` for the complete kit, `PS1_POPSLOADER.psu` for the application only, or `POPSLOADER.ELF` alone. Setup notes: [UDPFS setup and limitations](https://github.com/NathanNeurotic/POPSLoader/blob/1.4.9/docs/UDPFS_BDMA.md).

## Validation and limits

Assets come from the exact passing master CI run. The release check confirms every bundled Ember source file matches the pinned `NathanNeurotic/RiptOPL` commit byte-for-byte, including `ember.elf` and its licence. **These changes have not been tested on a real PS2 or in an emulator.** Ember and UDPFS remain experimental; supply your own BIOS and games. All 1.4.8 limits still apply.

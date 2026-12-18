# Cards: identity, known-good images, current state

Update this file after every live session on a card. "As of" dates matter: anything older than the
last session on that card is history, not state. Re-check BDFs after host reboots.

## Known-good base images

Each host keeps its cards' known-good full images in `/root/et-firmware/flash-thermal-<host>-card<N>.bin`
("thermal v2" build). Pin by sha256, not by filename; host-side `SHA256SUMS` files have been stale before.

| Image | sha256 | SP_BL2 | Notes |
|---|---|---|---|
| aifoundry2 card0, aifoundry3 card0 | `a70243b843138b3b27697d8aecea1946e73a07c0dfdd43471566693110fff3cb` | `89e1b4f (production)` | SP_BL1 `836a4ab`; Minions `836a4ab-dirty`; PMIC_FW_S0 = S1 = 1.5.0 `e7229d72`, linked 0x2000, boards 0 |
| aifoundry1 card0 | `cbcd3aba16f5780609c76842669856ff851d1890e385d3e6fd4ab5614d1b4c47` | `89e1b4f (production)` | SP_BL1 `836a4ab`; PMIC_FW_S0 = S1 = 1.6.1 `46e4c531-dirty` |
| aifoundry1 card1 | `18e331684bff0015dad7eac58190eee7f2a8e43a7aecf6b882a90f51b3f2b434` | `89e1b4f (production)` | SP_BL1 `836a4ab`; PMIC_FW_S0 = S1 = 1.3.0 `d77fc59e` (older PMIC family) |

Each card needs its own base: the PMIC blobs differ, and an OTA only skips the PMIC when the blob's hash
matches the PMIC the card runs.

The fleet's BL2 ELF for `89e1b4f` has sha256 `d2f0be53d4c88dc26207e9fb2bd0088e827d88f9d4b402063210fd80c8f0ec92`.
A local build of et-platform `89e1b4f` (production) reproduces its loaded bytes exactly (`etfw.py repro` OK,
2026-12-17); the whole ELF differs only in toolchain `.comment`/debug sections. et-platform `master` at
`1aaf55095` has the same firmware sources as `89e1b4f`.

## aifoundry3 card0  (as of 2026-12-17 17:04 local)

- PCI `0000:02:00.0`, devnum 0, `/dev/et0_mgmt`, lock `/run/lock/etsoc-shire0.lock`, Gen4 x8, 32 GB.
- PMIC 1.5.0, running slot 1, hash `e722...`; OTA of either image above skips the PMIC.
- **Active bank: BL2 `8def0b9dd (linux)`** = PR #143 v2: rail fix + no Maxion boot after a failed
  `Maxion_Init()` (sha256 `392081120fbda913f3c5d74fb0a4442d519ffb8b6be39ae9cd4472370337857b`). Rail 850 mV,
  stub alive on 4 harts, single-card test suite passed.
- **Passive bank: BL2 `275d41aff (linux)`** = PR #143 + Maxion clock debug op + rail fix
  (`fce32e7428cf072115d724d0b4502c621d6d5ffee8739fa5d43c37233b665891`). Production (`a70243b8...`) is the
  base image to roll back to.
- Any linux BL2 without the fix leaves the Maxion rail at 600 mV: about half the boots print
  `Error programming Maxion Core PLL` (plus one Critical `SP Runtime Error` event) and the Maxion runs only on
  those boots, on the reference clock. Fixed in et-platform PR #143 (rail from the VMIN LUT point that
  covers 1000 MHz, 850 mV on these cards).
- Users: services `etsoc1-demo` and `etsoc1-chatbot` hold the card; stop before, start after.
- After every card reset, re-apply the clock/TDP guard and check it prints `setting ...` then
  `verified minion=600MHz noc=400MHz tdp=0W`. Its success marker is keyed to the *host* boot, so a card reset
  does not invalidate it: reusing a marker path just prints `verified from boot marker` and changes nothing
  (seen 2026-12-17 13:49). Use a fresh marker path every time:
  `flock -w 60 /run/lock/etsoc-shire0.lock env ET_BOARD_CLOCK_MARKER=/tmp/et-board-clock-guard.$(date +%s).ok /usr/local/sbin/configure-et-board-clock`
- Serial consoles (connected 2026-12-17): FT4232H (no USB serial number) on host USB port `1-5`, 115200 8N1,
  no flow control. Stable names `/dev/serial/by-path/pci-0000:00:14.0-usb-0:5:1.<i>-port0`:

  Same channel order on aifoundry2 (tty numbers differ there).

  | i | tty | Console | Talks when |
  |---|---|---|---|
  | 0 | ttyUSB0 | PMIC (SAMD20) firmware, `>` prompt | SP->PMIC commands, regulator writes, SoC reset |
  | 1 | ttyUSB1 | Service Processor: ROM, BL1, BL2 (incl. `GIT version: <hash> (<variant>)`) | boot only; runtime logs go to the BAR0 trace |
  | 2 | ttyUSB2 | Master Minion dispatcher | MM boot (`MM_READY`) |
  | 3 | ttyUSB3 | Maxion (PR #143 boot stub prints hart 0 ID line) | Maxion boot |

  Since 2026-12-18 the `et-uart` service captures all four on every host (README, *Serial consoles*):
  `et-uart mark <m>` before a reset, `et-uart show card0-sp --since <m>` after. Do not open the ttys yourself
  (it steals bytes from the service); do not type into the PMIC console (it accepts commands, including reboot).
- Host: Ubuntu 24.04, kernel 7.0.0-44-generic; SSH runs in a namespace with read-only `/run`; logs under
  `/root`. Has `et-reset` and `et-who`. Normal temperature under tests: ~47 C.

## aifoundry2 card0  (as of 2026-12-17 16:26 local)

- PCI `0000:02:00.0`, devnum 0, `/dev/et0_mgmt`, Gen4 x8, 32 GB, PMIC 1.5.0 `e722`.
- Active BL2 `89e1b4f (production)` (thermal v2, from the SP console). Base image
  `/root/et-firmware/flash-thermal-aifoundry2-card0.bin`. Passive bank: the Maxion rail fix
  `275d41aff (linux)` (`fce32e74...`), booted once fine on this card.
- Users: GitHub Actions runner `actions.runner.aifoundry-org-hf-hackathon.aifoundry2-et-soc1` (check no
  `Runner.Worker` is running, then stop the service for the window); `et-usaged` logs holders. No clock guard.
- Warm reset 2026-12-17 13:53 via `et-reset 0`: back in <1 s at Gen4 x8; one correctable AER RxErr on root
  port `00:01.1` during the reset; no SP runtime error event.
- 2026-12-17: four OTAs (upstream linux, production, rail fix, production), every one skipped the PMIC and
  every reset was fine.
- History: on 2026-10-08 a warm reset after OTA did not re-enumerate and needed a cold power cycle; resets on
  2026-10-10 and 2026-12-17 were fine. Ran hot once (71-74 C idle), later ~47 C.
- Serial consoles (connected 2026-12-17): FT4232H on host USB port `1-5`, 115200 8N1. An older FT232R
  (serial `AG0KDA8K`, port `1-6`, purpose unknown, silent) takes `ttyUSB0`, so the tty numbers are shifted by
  one against aifoundry3; use `/dev/serial/by-path/pci-0000:00:14.0-usb-0:5:1.<i>-port0`:
  i=0 `ttyUSB1` PMIC, i=1 `ttyUSB2` SP, i=2 `ttyUSB3` Master Minion, i=3 `ttyUSB4` Maxion (silent with the
  production BL2, which does not start Maxion).

## aifoundry1 card0 and card1  (as of 2026-12-17 16:28 local)

- Both cards: active bank = their `/root/et-firmware/flash-thermal-aifoundry1-card<N>.bin` (restored
  16:26/16:28), passive bank = the Maxion rail fix `275d41aff (linux)` composed on that card's base
  (card0 `3e5738a0...`, card1 `72046ffb...`), each booted once fine (stub alive).
- card0 `0000:01:00.0` devnum 0 `/dev/et0_mgmt`, 32 GB, PMIC 1.6.1 `46e4`, BL2 `89e1b4f (production)`, boot
  counters 10/10 (SP console). Overheats under load, watch temperature.
- card1 `0000:02:00.0` devnum 1 `/dev/et1_mgmt`, 16 GB, PMIC 1.3.0 `d77f`. The linux BL2 and the Maxion stub
  run fine on it; Maxion payload layouts that assume 32 GB of DRAM do not fit. No serial console yet.
- The stock `dev_mngt_service` opens both cards' nodes whatever `-n` says: quiesce and lock **both** cards
  (`et-reset` takes both locks itself).
- Users: GitHub Actions runner `actions.runner.nekkoai-hf-hackathon.aifoundry1-et-soc1` (stop it for the
  window after checking no job runs; `et-lab-health` reports `jobs running`). `et-opens`/`et-usaged` log opens.
- Serial consoles (connected 2026-12-17): one FT4232H on host USB port `1-5`, wired to **card0 only** (a
  reset of card1 produced nothing on any port). The BeagleV-Fire console, an FT232R (serial `A50285BI`, port `1-8`, owned by `bvf-lab`; `et-uart`
  sniffs it over usbmon as `bvf`), holds `ttyUSB0`, so tty numbers are shifted as on aifoundry2: by-path `usb-0:5:1.<i>` i=0 `ttyUSB1` PMIC,
  i=1 `ttyUSB2` SP, i=2 `ttyUSB3` Master Minion, i=3 `ttyUSB4` Maxion (silent with the production BL2).
- Warm resets 2026-12-17 13:57 (card0) and 13:58 (card1): both back in <=1 s at Gen4 x8, `et-lab-health`
  OK afterwards. For card0 the stock CLI then crashed (`SIGABRT`: reopening `/dev/et0_mgmt` while the card
  was being re-added gave `Operation not permitted`); the reset itself was fine. card0's root port logs
  correctable PCIe errors all day (318 since boot), not caused by the reset.

## soc5 (bench)

Bench card with a physical SPI programmer and power control; the only place where a non-booting card can be
recovered quickly. Use it for risky changes (PMIC, layout, new boot paths), not as a mandatory rehearsal for
an SP_BL2-only OTA. Its state is whatever the last bench session left; check before use.

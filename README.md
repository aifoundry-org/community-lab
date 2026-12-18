# AI Foundry community lab

The community lab is a handful of machines that [AI Foundry](https://github.com/aifoundry-org) shares
with anyone hacking on open AI hardware and software, mainly on the **ET-SoC-1**: a RISC-V many-core chip
with 1088 ET-Minion cores for vector/tensor work, four out-of-order ET-Maxion RV64 cores that can run an
operating system, and a service processor that boots and manages the chip. Its firmware, runtime, Linux
driver and emulator are open in [et-platform](https://github.com/aifoundry-org/et-platform). People use the
lab for llama.cpp and other inference work on the Minions, operating-system ports to the Maxions (9front,
9legacy, OpenSBI), firmware work and CI.

This repository holds the shared notes and tools for running that hardware. Read it before you touch a card.

## Getting access

Every machine is on our **Tailscale** network, and that is the way in: the machines are not reachable from
the internet. To join, ask on our **[Discord](https://discord.gg/WNKvkefkUs)**. Say who you are and what you
want to work on; we add you to the tailnet and give you an account on the machines you need. Once you can log
in, run `et-lab-start` on the host: it checks the cards and who uses them, sets up what your account is missing
and prints the house rules (`et-lab-start --check` only looks).

## The machines

All three hosts are identical desktops: Gigabyte Z590 AORUS MASTER boards with an 11th-gen Intel Core CPU,
Ubuntu 24.04, one Samsung 980 PRO NVMe disk and one or two ET-SoC-1 PCIe cards (Gen4 x8).

| Host | CPU, RAM | ET-SoC-1 cards | Also |
|---|---|---|---|
| **aifoundry1** | i7-11700K (8C/16T), 128 GB | card0 (32 GB, serial consoles) and card1 (16 GB) | BeagleV-Fire, gateway for the wired network, CI runner |
| **aifoundry2** | i5-11600 (6C/12T), 64 GB | card0 (32 GB, serial consoles) | CI runner |
| **aifoundry3** | i7-11700K (8C/16T), 32 GB | card0 (32 GB, serial consoles) | ET-SoC-1 demo and the ET-Minion ISA chatbot (web apps) |

Each card's four UARTs (PMIC, service processor, Master Minion, Maxion) are wired to a USB serial adapter
on its host (aifoundry1: card0 only). The per-card details, the firmware in each flash bank and the console
map are in [etsoc1-firmware/cards.md](etsoc1-firmware/cards.md).

The CI runners are GitHub Actions self-hosted runners for the `hf-hackathon` repositories and run jobs on the
card(s) of their host. A job that is running owns the card: check before you take it.

### BeagleV-Fire

A [BeagleV-Fire](https://www.beagleboard.org/boards/beaglev-fire) (Microchip PolarFire SoC: four SiFive
U54 RV64GC application cores plus an E51 monitor core, 2 GB LPDDR4 and an FPGA fabric) hangs off
**aifoundry1**. Its serial console is aifoundry1's FT232R USB adapter (`/dev/ttyUSB0`, serial `A50285BI`), and
it is on the lab's wired network at `10.45.0.60`. The `bvf-lab` agent on aifoundry1 drives it: it boots kernels
submitted to it (mainly [9front](https://github.com/aifoundry-org/9front)), runs the userland tests and can
power-cycle the board back into Linux. Do not grab the console or reboot the board while the agent has a job;
ask on Discord first.

### Networks

- **Private wired network**: the three hosts' 10 GbE ports (Aquantia AQC107) form a private Ethernet,
  `10.45.0.0/24`, between the machines of the lab: aifoundry1 `10.45.0.1`, aifoundry2 `10.45.0.2`,
  aifoundry3 `10.45.0.3` (the hosts also know them as `aifoundryN-eth`), plus the BeagleV-Fire and other lab
  devices. aifoundry1 is its gateway: it runs DHCP for it and NATs it to the internet. Host-to-host copies of
  firmware images and models are fastest here, and Tailscale uses it for direct connections between the hosts.
- **Uplink**: the hosts reach the internet over Wi-Fi; the wired network has no other way out than aifoundry1.
- **Tailscale**: the way in from outside (see *Getting access*). Use the machines' Tailscale names
  (`aifoundry1`, `aifoundry2`, `aifoundry3`). The private wired network is not routed through Tailscale; reach
  the BeagleV-Fire and other wired devices from aifoundry1.

## Sharing the cards

The cards are shared, and an ET-SoC-1 card is easy to wedge for everyone at once. The hosts have a set of lab
tools for this; their source, install notes and history are in `tools/lab/` of
[yaroslavvb/et-soc1-prototyping](https://github.com/yaroslavvb/et-soc1-prototyping/tree/main/tools/lab):

- `et-who` lists who holds a card (`/dev/et*` nodes and card locks); `et-who --check` fails if anyone does.
- Run anything that uses card N under `flock /run/lock/etsoc-shire<N>.lock`, and hold the lock for the whole
  sequence; some monitors open the card whenever the lock is free.
- `et-lab-health` is a read-only health check of the host and its cards; `et-lab-manifest` prints the machine
  facts a measurement should record; `et-usage` shows who used the cards and when; `et-pvt-top` is a live
  temperature/voltage readout per shire (it opens the card itself, so take the lock; not on aifoundry3). Its
  source is [etsoc1-firmware/tools/et-pvt-top](etsoc1-firmware/tools/et-pvt-top).
- `et-reset N` is a checked reset of one card. Coordinate on Discord first: it kills whatever runs on it.
- Firmware changes (OTA) follow [etsoc1-firmware/AGENTS.md](etsoc1-firmware/AGENTS.md), no shortcuts.

## In this repository

- [etsoc1-firmware/](etsoc1-firmware/AGENTS.md): rebuilding and OTA-installing ET-SoC-1 service-processor
  firmware on the lab's cards. Start with its `AGENTS.md`; per-card state is in `cards.md`; `tools/` has the
  offline image tool `etfw.py` and the live PVT monitor `et-pvt-top` (each with a `test_*.py`).
- [AGENTS.md](AGENTS.md): where coding agents start.

## Related repositories

[et-platform](https://github.com/aifoundry-org/et-platform) (firmware, runtime, driver, emulator),
[llama.cpp](https://github.com/aifoundry-org/llama.cpp) (ET backend),
[9front](https://github.com/aifoundry-org/9front), [9legacy](https://github.com/aifoundry-org/9legacy) and
[opensbi-maxion](https://github.com/aifoundry-org/opensbi-maxion) (operating systems on the Maxions),
[et-boards](https://github.com/aifoundry-org/et-boards) (boards and cards based on ET),
[hf-hackathon](https://github.com/aifoundry-org/hf-hackathon) (the CORE-ET hackathon).

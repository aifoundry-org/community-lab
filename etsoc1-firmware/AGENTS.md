# ET-SoC-1 service-processor firmware: field manual for agents

This covers rebuilding the service-processor BL2 (SP_BL2) firmware and installing it over the air (OTA) on the
lab's PCIe ET-SoC-1 cards, from source checkout to a tested card. It was rewritten after the first fully
documented end-to-end run (aifoundry3 card0, 2026-12-17) and updated after the same day's work on all lab
cards.
Facts are marked **proven** (observed on a card), **source** (read in et-platform code) or **unproven**.
Per-card facts and known-good image pins live in [cards.md](cards.md). Update both after every deployment.

Tools (paths below are relative to this directory): [`tools/etfw.py`](tools/etfw.py) (stdlib Python 3.9+,
offline; `trace` only reads BAR0) and [`tools/et-pvt-top`](tools/et-pvt-top) (live per-shire temperatures and
voltages over `DM_CMD_GET_ASIC_PVT_SAMPLES`; opens the card, so run it under the card lock). Tests:
`python3 tools/test_etfw.py`, `python3 tools/test_et_pvt_top.py`.

## 1. Rules that actually matter

Each rule is here because breaking it has cost a card, a day or someone else's job. Everything else is judgement.

1. **Know which card you are touching.** The fleet has no JTAG and no remote SPI programmer. `etN` numbering
   follows enumeration; bind host + PCI BDF + `/sys/bus/pci/devices/<BDF>/devnum` + `/dev/etN_mgmt` before each
   live step. On a two-card host, the stock `dev_mngt_service` opens *every* card's management node even with `-n`.
2. **Base = that card's own pinned known-good full flash image** (cards.md). Never another card's image, never a
   file whose sha256 you have not checked, never a host `SHA256SUMS` you have not re-verified (aifoundry3's was stale).
3. **Change only SP_BL2 in file half 1** and prove it with `etfw.py verify` (it compares every byte of the 4 MiB
   file). Changing PMIC, config, DRAM-training or partition layout is a different, riskier project.
4. **Lab BL2 variants are `production` and `linux` only.** `fast-boot`, `testframework` and `mdi_enabled`
   change what BL2 loads or serves and can leave a card without a working update path.
5. **Quiesce, then lock.** Stop the host's services that use the card, check nothing holds `/dev/et*` (`et-who
   --check` where installed, or `fuser`/`lsof`; run it *before* taking the lock, it counts your own lock as a
   holder), and run every management command under `flock -w 60 /run/lock/etsoc-shire<N>.lock`. Polling
   monitors open the node whenever the lock is free, so hold the lock across a multi-command sequence and wait
   a few seconds for their last open to close. Never `kill -9` a process holding a card node; it can wedge the driver.
6. **One OTA, then look.** If an OTA returns non-zero or times out, read the trace (section 5) before doing
   anything else. A second OTA before reset writes the *same* passive bank again; a blind retry destroys evidence.
7. **Never send `DM_CMD_MM_RESET`** (or run tests that do) on fleet cards: it wedges the Master Minion; the fix is
   not on et-platform `master` as of 2026-12-17. Same reason: never run `ctest` or the `devicemanagement` gtests
   on a fleet host; they include MM-reset, firmware-update and certificate commands.
8. **No OTA while a Maxion payload is staged** in SP scratch (`0x8004001000`): the host uploads the OTA file into
   the same scratch area, which is not reserved from allocators. Stop the payload first.
9. **Card-specific post-reset duties** (e.g. aifoundry3's clock/TDP guard) are listed in cards.md. Do them.

Retired requirements (do not reintroduce without new evidence): a soc5 bench rehearsal before every fleet OTA;
whole-ELF bit-identity with the fleet build (only loaded bytes matter; `.comment`/debug differ per toolchain);
per-step written approval gates inside a session the owner already authorised; the legacy `et-imgcheck` /
`et-flashdiff` / `compose-bl2-candidate.sh` chain (replaced by `etfw.py`, which reproduces its output byte for
byte and has no hidden fallback to `~/work/backups/*.bin` from a different card).

## 2. How the flash and the OTA work

**Flash** (source + proven): 4 MiB SPI, two 2 MiB banks. The file has two halves with a `PART` header (CRC'd)
and a region table each: `PRIORITY_DESIGNATOR`, `BOOT_COUNTERS`, `CONFIGURATION_DATA`, `SP_BL1`, `SP_BL2`, the
three Minion images, `MAXION_BL1`, DRAM training blobs, `PMIC_FW_S0/S1`, ... Each region holds a 16-byte `FILE`
header (`FILE`, 16, length, CRC32) then the payload, then zero padding. SP_BL2's reservation is 479232 B (479216 B
usable after the FILE header). Executables are `EEFH` images: 3228-byte header (version info, unsigned
certificate area, load regions, entry, SHA-256 of body) + loaded segments. Fleet cards boot unsigned images;
the only header bytes that depend on when you pack are the timestamp at offsets 1972-1979.

**`DM_CMD_SET_FIRMWARE_UPDATE`** (source: `ServiceProcessorBL2/services/firmware_update.c`, proven on aifoundry3):

1. The host copies the file into SP scratch, then the SP validates headers.
2. The SP erases the whole **passive** bank and programs **file half 1 only** into it, then reads it back.
   File half 2 is never used by OTA. The running (active) bank's payload is not rewritten.
3. It rewrites the passive bank's configuration region using the *running* firmware's persistent config
   (only if the incoming config version is not older). This is partial, not a byte copy.
4. PMIC step: if the PMIC runs slot 1 it considers `PMIC_FW_S0` from the newly written bank (slot 0 ← S0,
   slot 1 ← S1). If the first **4 characters** of the metadata git hash equal the running PMIC's, it skips
   (expected line: `PMIC FW current and new image same, skipping PMIC update.`). Otherwise it may reprogram the
   PMIC's inactive slot. Downgrade protection compares the major version only.
5. Only if the PMIC step succeeds: priority metadata is rewritten so the passive bank boots next
   (`priority counters updated!`). Then `Device firmware update completed after N seconds`.
6. Nothing switches until a reset. The OTA itself is ~16 s; give the CLI a generous outer timeout (420 s).

Consequences: always send a full 4 MiB file (the SP has no received-length check; a short file can program
stale scratch); never rely on file half 2 as a fallback; after a successful OTA + reset the *previous* firmware
sits in the now-passive bank, and the *next* OTA overwrites it.

**Fallback is unproven.** Boot counters exist (attempted/completed, `DM_CMD_GET_FIRMWARE_BOOT_STATUS` reports
whether they match) but automatic ROM fallback to the other bank has never been observed on these cards.
`DM_CMD_SET_FIRMWARE_VALID` is not implemented. Treat "the old bank will rescue us" as false; the real
recovery path for a card that no longer answers on PCIe is physical (bench SPI programmer), i.e. days.
That is why the outbound OTA (section 6) matters.

**PMIC blobs**: SAMD20 images are slot-linked (slot 0 at `0x2000`, slot 1 at `0x20800`); copying a blob into
the other slot does not relocate it. Several fleet images carry the *same* blob in S0 and S1 (aifoundry2/3:
1.5.0 `e7229d72`, linked at `0x2000`, board mask 0); they are safe only because the hash prefix matches the
running PMIC and the step is skipped. `etfw.py inspect` shows version, hash, link address and board mask.

## 3. Build

```sh
git -C et-platform config core.abbrev 7          # fleet images carry 7-char hashes (git may print more if needed)
# configure AFTER the final commit: the git hash is cached at cmake time (stale hash => wrong identity)
cmake -S et-platform/device-api -B b/api -DCMAKE_PREFIX_PATH=/opt/et -DCMAKE_INSTALL_PREFIX=$PWD/b/prefix
cmake --build b/api -j2 && cmake --install b/api
cmake -S et-platform/device-bootloaders -B b/boot \
  -DCMAKE_TOOLCHAIN_FILE=/opt/et/lib/cmake/riscv64-ec-toolchain.cmake -DCMAKE_BUILD_TYPE=Release \
  -DCMAKE_INSTALL_PREFIX=$PWD/b/prefix -DdeviceApi_DIR=$PWD/b/prefix/lib/cmake/deviceApi \
  -DCMAKE_PREFIX_PATH="$PWD/b/prefix;/opt/et;/opt/et/lib/cmake;/opt/et/lib/cmake/cmake-modules" \
  -DCMAKE_MODULE_PATH="$PWD/et-platform/cmake;$PWD/et-platform/cmake-modules;/opt/et/lib/cmake/cmake-modules" \
  -DBUILD_DOC=OFF -DENABLE_WARNINGS_AS_ERRORS=OFF
cmake --build b/boot -j2 --target ServiceProcessorBL2_linux.elf      # or ServiceProcessorBL2_production.elf
```

The ELF is `b/boot/src/ServiceProcessorBL2/ServiceProcessorBL2_<variant>.elf`. Commit first: a `-dirty` hash
is refused by `compose` unless you pass `--allow-dirty` and record the diff. `-j2` and a 2 GiB `ulimit -v`
keep small VMs alive; the build needs ~2 GiB of disk.

Firmware *version numbers* (e.g. BL2 0.22.0) do not change between builds. Identity is the git hash string
`GIT version: <hash> (<variant>)` compiled into BL2, or a feature only the new build has.

**Toolchain gate, once per build machine/toolchain:** build the commit the card's base carries (cards.md) in
the `production` variant and run `etfw.py repro --base BASE --base-sha256 PIN --elf THAT.elf`. `RESULT: OK`
means your toolchain emits the same loaded bytes the fleet runs. If it fails, stop and find out why before
building anything new with it.

## 4. Compose and check the candidate (offline)

```sh
tools/etfw.py compose --base flash-thermal-<host>-card<N>.bin --base-sha256 <PIN from cards.md> \
  --elf b/boot/src/ServiceProcessorBL2/ServiceProcessorBL2_linux.elf --variant linux \
  --src et-platform --out cand-<date>/
```

It pins the base, checks the ELF (RISC-V, entry `0x40400000`, one identity string, variant, clean, matches
`--src` HEAD), packs the EEFH, checks it against the BL2 the base already carries (type, entry, region count,
region-0 address, body hash, fits the reservation), inserts it into SP_BL2 of file half 1, runs the same
whole-file proof as `etfw.py verify` (rule 3 is satisfied by `RESULT: OK`), prints the PMIC blobs the OTA will
consider, and only then writes `candidate.bin`, `SP_BL2.img`, `SP_BL2.running.img` and `manifest.json` into a
new directory. Keep `SP_BL2.img`: a repack gets a new timestamp (`--timestamp-from SP_BL2.img` reproduces the
exact candidate later). Push the source commit somewhere others can fetch before you deploy it.

**PMIC decision.** The OTA picks the blob for the PMIC's inactive slot (running slot 1 -> `PMIC_FW_S0`,
running slot 0 -> `PMIC_FW_S1`) and skips the PMIC if the first 4 characters of that blob's hash (`e722` of
`e7229d72`) equal the running PMIC's 4-character hash. The running slot and hash are printed in every OTA
trace (`PMIC FW (active slot 0x1) git hash: e722`); cards.md records the last values seen. If the blob that
will be picked does not match, or you do not know the running values, stop: that OTA would reprogram the PMIC.

## 5. Install (live)

Run on the card's host as root, in one log directory, e.g. `/root/fwtest-<id>-<date>/`. Before the window:
know who can power-cycle the host if the card does not come back (cards.md), and have the base file on the host.

1. **Stage**: copy `candidate.bin` to the host; check it is 4194304 bytes and its sha256 equals
   `candidate_sha256` in `manifest.json`. Check the host's base file against its pin (it is the rollback file).
2. **Quiesce**: stop the host services listed in cards.md; confirm no holders of `/dev/et*` (rule 5). Stop any
   Maxion payload (rule 8). Services stay stopped until step 10. On a host where the CLI opens every card
   (aifoundry1), stop users of all cards.
3. **Trace before**: `tools/etfw.py trace --bdf <BDF> --save pre-trace.bin --lines 5`.
4. **OTA**, from a script run as a transient unit so an SSH drop cannot kill it half way:
   ```sh
   cat > ota.sh <<'EOF2'
   #!/bin/bash
   D=/root/fwtest-<id>-<date>; BDF=0000:02:00.0; N=0
   cd "$D" || exit 1
   [ "$(cat /sys/bus/pci/devices/$BDF/devnum)" = "$N" ] && [ -e /dev/et${N}_mgmt ] || { echo wrong card; exit 1; }
   echo "<candidate sha256>  candidate.bin" | sha256sum -c || exit 1
   flock -w 60 /run/lock/etsoc-shire$N.lock timeout 420 /opt/et/bin/dev_mngt_service \
     -m DM_CMD_SET_FIRMWARE_UPDATE -n $N -i "$D/candidate.bin" > ota.log 2>&1
   rc=$?; echo $rc > ota.exit; exit $rc
   EOF2
   chmod 700 ota.sh && systemd-run --unit=et-ota-$(date +%H%M%S) --wait --collect -p WorkingDirectory="$PWD" "$PWD/ota.sh"
   ```
   Success: exit 0, `Service request succeeded`, ~16 s device latency. If SSH dropped, find the outcome with
   `journalctl -u et-ota-*` and `ota.exit`; a missing `ota.exit` means the unit was killed or is still running.
5. **Trace check**: `tools/etfw.py trace --bdf <BDF> --save ota-trace.bin --check-ota --before pre-trace.bin`.
   It requires, in order: all loaded bytes verified, PMIC skipped, priority counters updated, update completed;
   no error lines; and that these lines are new. If it fails, stop and keep the card as it is (rule 6); do not
   reset into an unverified bank.
6. **Reset**: `et-reset <N>` (host tool: checks holders, takes the lock, sends `DM_CMD_RESET_ETSOC`, waits for
   re-enumeration) or, under the lock, `timeout 10 dev_mngt_service -m DM_CMD_RESET_ETSOC -n <N> -u 9000`
   (`-u` is the request timeout in ms). Expect `Device is resetting` lines, one `Error Event Detected` (seen on
   a good reset too), and the card back within seconds. Then re-check BDF -> devnum -> `/dev/etN_mgmt` and the
   link (`lspci -s <BDF> -vv | grep LnkSta`: 16GT/s x8). If it does not come back, do not loop; see section 7.
7. **Card-specific post-reset duties** (cards.md), then verify they took effect on the card. A guard that
   says it is already done is not verification (aifoundry3's clock guard skipped after a card reset).
8. **Identity**: prove the new BL2 runs. If the card has serial consoles (cards.md), `et-uart mark` before the
   reset and `et-uart show card0-sp --since <mark>` after it (README, *Serial consoles*): the SP console prints `GIT version: <hash> (<variant>)` at boot, which settles it. Otherwise use
   a command only this build has: for linux builds with PR #143, `et-maxion status` (`DM_CMD_MAXION_CTL`, tool in
   et-platform `device-bootloaders/tools/maxion/`) also shows whether the Maxion stub runs (magic `0xdeadbeef`,
   4 harts). Linux builds with the rail fix print `MAXION rail: requested 850 mV ... readback 850 mV` on the SP
   console; a lower value means the Maxion clocks will not work.
   A feature check tells old from new, not one new build from another; say which you proved. After reset the
   BAR0 log window may hold only a line or two, without the `GIT version` line; that is not a failure.
9. **Tests**, under the lock, one at a time, always with `--mode=pcie` (without it some run on the simulator and
   pass without touching the card). Expected results on a healthy single card:
   ```sh
   /opt/et/bin/pcie_test_code_loading --mode=pcie      # 3/3
   /opt/et/bin/pcie_test_memcpy --mode=pcie --gtest_filter=-*memcpyD2DCheckExceptions*:*simpleMemcpyD2D*
                                                       # 4/4 (the excluded D2D tests need 2 cards)
   /opt/et/bin/pcie_test_device_errors --mode=pcie     # 3/3
   /opt/et/bin/pcie_test_dma_errors --mode=pcie        # 2/2 (rare heap-corruption flake, see section 7)
   /opt/et/bin/pcie_test_abort --mode=pcie             # 4/4
   /opt/et/bin/pcie_st_launchKernel1M --mode=pcie      # 2/2, ~77 s
   ```
   Read the gtest summary and exit code, not a wrapper's filtered output. Check temperature between tests
   (`et-pvt-top -d <N> -1 -t` under the lock, or `dev_mngt_service -m DM_CMD_GET_MODULE_CURRENT_TEMPERATURE`)
   against the card's normal value in cards.md.
10. **Outbound OTA** (section 6), still in the same window, unless the card's owner decides otherwise.
11. **Restore** the services you stopped and check they work with the card. Record the result in cards.md:
    what you *verified* is in each bank vs. what you infer, shas, tests, anything odd.

## 6. Rollback and the outbound OTA

Rollback is the install procedure (steps 3-9) with the card's **pinned base** as the file. It writes the
passive bank (which held the previous firmware, now overwritten), skips the PMIC if section 4's check still
holds (re-check it from the fresh trace), and swaps priority back. It is not a byte-exact restore: the
configuration region is merged from the running firmware again. It needs the new firmware's updater to work,
which is exactly what it proves: until a new BL2 has successfully installed something else, it may be a dead
end. Record "outbound OTA unproven" in cards.md until it has. If you want the new build to stay, OTA it again
afterwards (same candidate file, same checks).

## 7. When something goes wrong

- **OTA non-zero / timeout**: card state is unknown. Read the trace. If priority was not updated, the active
  bank still boots the old firmware; the passive bank may be half-written. Do not reset or retry until you know
  which step failed. Report with the trace dump.
- **Card missing after reset**: check `dmesg` and `lspci`. One PCI remove/rescan is reasonable; repeated
  resets are not (aifoundry2 has a history of warm-reset re-enumeration failures that later cleared after a cold
  power cycle). A cold power cycle needs the host owner. If the card answers nothing after that, it needs the
  bench SPI programmer; stop and hand over with all logs.
- **Driver wedged / node held forever**: do not `kill -9`; stop the owning service cleanly or ask the host owner.
- **SP stops answering management commands but the card is still on PCIe** (seen once, from a Maxion clock
  experiment): on the PMIC console (cards.md) send `rsoc` (SoC reset, the console's own command), then one PCI
  remove + rescan of the BDF, then a normal `et-reset <N>` to resync the host queues. Only with a serial console
  wired to that card; otherwise it needs the host owner's cold power cycle.
- **Tests fail after a good OTA**: compare with the baselines above before blaming the build (the D2D tests
  need two cards). A heap-corruption abort in dma_errors has been seen on known-good firmware: check `dmesg`
  and that the card still answers before rerunning it once. Roll back (section 6) if the card is someone's daily driver.

## 8. Traps that cost time before

- Host `/dev/mtd0` on fleet machines is the host BIOS flash, not the card. Never touch it.
- Telemetry tools and management commands share a single-open node; stop monitors before maintenance.
- PVT telemetry v1 and v2 share the command but not the temperature encoding; match host and firmware.
- A disk-full build VM silently corrupts builds and artifacts; check `df` before building.
- `et-reset` refuses ("cannot read the kernel log") when the last kernel message is a multi-line event
  (the card's `Error Event Detected` blocks). Write a line first: `echo "reset card N" > /dev/kmsg`.
- Linux-variant BL2 builds from a fresh cmake tree fail with `maxion_bootrom.h: No such file` on
  `89e1b4f`/`1aaf55095`: build target `maxion_boot_rom` first (missing dependency; PR #143 fixes it).
- With `RT_ERROR_THRESHOLD 0` every `LOG_LEVEL_ERROR` line in BL2 raises a Critical `SP Runtime Error`
  event (`Count Beyond Threshold: n` = errors since boot). An unsupported management command (e.g.
  `et-maxion` against a BL2 without command 75) is enough to raise one.
- Maxion (linux BL2): check the rail before blaming PLLs or clocks. BL2 before the fix set it from VMIN LUT
  point 0 (600 mV) for a 933/1000 MHz target; at 600 mV PLL lock is random and the boot RAM corrupts.
- `systemd-run` starts in `/`: pass `-p WorkingDirectory=...` or absolute paths.
- SP runtime logs (OTA progress, command errors) go to the BAR0 trace (`etfw.py trace`), not to the SP serial
  console, which only shows the boot.
- `et-reset` ends with "next: a short test kernel ... shows whether the Master Minion takes work again": advice,
  not an error. A management CLI that had the node open across the reset may abort; harmless.
- A card-clock guard that reports "verified from boot marker" did nothing (aifoundry3, cards.md): use a fresh
  marker path after every card reset.
- `scp` of several remote files: quote the remote brace list or loop; `{a,b}` is expanded locally.
- aifoundry3's SSH sessions run in a mount namespace with read-only `/run` and parts of root; write logs
  under `/root` and do not try to remount.

## 9. Keeping this manual alive

After every live session: update cards.md (what each bank holds, pins, open items) and put what the next
person needs to know (a new trap, a changed step) into this file. Keep raw logs and session diaries elsewhere.
If a rule here was wrong or useless, change it in the same commit and say why. Keep private material (NDA
documents, credentials, internal addresses) out of this repository.

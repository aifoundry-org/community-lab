#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""etfw: offline image tooling and a read-only trace reader for ET-SoC-1 service-processor firmware.

Standard library only (Python >= 3.9). Nothing here opens a management node or writes to a card.

  etfw.py inspect FILE                         flash image (4 MiB), EEFH image or ELF: print what it is
  etfw.py pack ELF OUT [--type bl2] [--timestamp-from IMG | --timestamp ISO]
  etfw.py compose --base BASE.bin --base-sha256 HEX --elf BL2.elf --out NEWDIR
                  [--variant production|linux] [--src GIT_DIR] [--allow-dirty] [--timestamp-from IMG]
  etfw.py verify  --base BASE.bin --base-sha256 HEX --cand CAND.bin --img SP_BL2.img
  etfw.py repro   --base BASE.bin --base-sha256 HEX --elf BL2.elf
  etfw.py trace   [--bdf 0000:02:00.0 | --file DUMP.bin] [--save DUMP.bin] [--check-ota [--before PRE.bin]]
                  [--allow-pmic-update]

Exit status: 0 = OK, 1 = a check failed, 2 = usage error. See ../AGENTS.md for when to use which.
"""
import argparse, datetime, hashlib, json, mmap, os, re, struct, subprocess, sys, zlib

MIB = 1024 * 1024
FLASH, HALF, BLOCK = 4 * MIB, 2 * MIB, 4096
PART_TAG, FILE_TAG, EEFH_TAG, EIMG_TAG = 0x54524150, 0x454C4946, b"EEFH", 0x474D4945
HDR = 3228                       # ESPERANTO_IMAGE_FILE_HEADER_t
PUB, SEC = 1948, 2204            # offsets of the public / secret image-info blocks inside the header
TS = (1972, 1980)                # 8-byte pack timestamp; the only header bytes that depend on when you packed
BL2_ENTRY = 0x40400000
TYPES = {"bl1": 1, "bl2": 2, "machine": 3, "master": 4, "worker": 5, "maxion": 7}
REGION_TYPE = {"SP_BL1": 1, "SP_BL2": 2, "MACHINE_MINION": 3, "MASTER_MINION": 4, "WORKER_MINION": 5, "MAXION_BL1": 7}
NAMES = {1: "PRIORITY_DESIGNATOR", 2: "BOOT_COUNTERS", 3: "CONFIGURATION_DATA", 4: "VAULTIP_FW",
         5: "SP_CERTIFICATES", 6: "SW_CERTIFICATES", 7: "COMM_CERTIFICATES", 8: "SP_BL1", 9: "SP_BL2",
         10: "PCIE_CONFIG", 11: "DRAM_TRAINING", 12: "MACHINE_MINION", 13: "MASTER_MINION", 14: "WORKER_MINION",
         15: "MAXION_BL1", 16: "DRAM_TRAINING_PAYLOAD_800MHZ", 17: "DRAM_TRAINING_PAYLOAD_933MHZ",
         18: "DRAM_TRAINING_PAYLOAD_1067MHZ", 19: "DRAM_TRAINING_2D", 20: "DRAM_TRAINING_2D_PAYLOAD_800MHZ",
         21: "DRAM_TRAINING_2D_PAYLOAD_933MHZ", 22: "DRAM_TRAINING_2D_PAYLOAD_1067MHZ", 23: "PMIC_FW_S0",
         24: "PMIC_FW_S1"}
LAB_VARIANTS = ("production", "linux")       # fast-boot, testframework, mdi_enabled: never on a lab card
GIT_RE = re.compile(rb"GIT version: ([0-9A-Za-z._+-]+) \(([a-z_-]+)\)\n")


class Fail(Exception):
    pass


class Checks:
    """Collects ok/FAIL lines; a run passes only if no FAIL was recorded."""
    def __init__(self):
        self.failed = 0

    def __call__(self, cond, msg):
        print(("ok    " if cond else "FAIL  ") + msg)
        self.failed += not cond
        return bool(cond)

    def info(self, msg):
        print("      " + msg)


def sha(b):
    return hashlib.sha256(b).hexdigest()


def read(path):
    with open(path, "rb") as f:
        return f.read()


def pinned(path, want):
    d = read(path)
    if sha(d) != want.lower():
        raise Fail(f"{path}: sha256 {sha(d)} is not the pinned {want}")
    return d


# ---------------------------------------------------------------- ELF (64-bit little-endian only)

def elf_load_segments(data):
    """Return (machine, entry, [(paddr, bytes, memsz)]) for PT_LOAD segments with memsz > 0."""
    if data[:4] != b"\x7fELF" or data[4] != 2 or data[5] != 1:
        raise Fail("not a little-endian ELF64 file (pass the .elf, not a .bin or .img)")
    machine, = struct.unpack_from("<H", data, 18)
    entry, phoff = struct.unpack_from("<QQ", data, 24)
    phentsize, phnum = struct.unpack_from("<HH", data, 54)
    segs = []
    for i in range(phnum):
        p_type, _fl, off, _va, paddr, filesz, memsz, _al = struct.unpack_from("<IIQQQQQQ", data, phoff + i * phentsize)
        if p_type == 1 and memsz > 0:
            segs.append((paddr, data[off:off + filesz], memsz))
    return machine, entry, segs


def elf_identity(data):
    """BL2 prints 'GIT version: <hash> (<variant>)' at boot; the string is in its loaded data."""
    _m, _e, segs = elf_load_segments(data)
    hits = GIT_RE.findall(b"".join(s[1] for s in segs))
    if len(hits) != 1:
        return None, None
    return hits[0][0].decode(), hits[0][1].decode()


# ---------------------------------------------------------------- EEFH executable image

def pack_eefh(elf, itype, timestamp):
    """Byte-compatible with the et-mkimage that produced the fleet images (unsigned image: certificate,
    signature and MAC are zero). timestamp: 8 raw bytes for header offsets 1972-1979."""
    _m, entry, segs = elf_load_segments(elf)
    if not 1 <= len(segs) <= 8:
        raise Fail(f"ELF has {len(segs)} loadable segments; need 1..8")
    body, regions, verinfo = b"", [], None
    for paddr, data, memsz in segs:
        load = (len(data) + 127) // 128 * 128
        regions.append((paddr, len(body), load, memsz))
        i = data.find(b"EVPT")
        if i >= 0 and data[i + 152:i + 156] == b"EVET":
            verinfo = data[i:i + 156]
        body += data + bytes(load - len(data))
    if verinfo is None:
        raise Fail("no image version info block (EVPT..EVET) in the ELF")
    pub = struct.pack("<6I", EIMG_TAG, 0, 0, struct.unpack_from("<I", verinfo, 4)[0], itype, 0) + timestamp
    pub += struct.pack("<I", 1) + hashlib.sha256(body).digest().ljust(64, b"\0") + struct.pack("<I", len(body))
    pub += verinfo[8:40] + verinfo[40:152] + bytes(8)
    sec = struct.pack("<4I", len(regions), 1, entry & 0xFFFFFFFF, entry >> 32) + bytes(48)
    for addr, off, load, memsz in regions:
        sec += struct.pack("<6I", addr & 0xFFFFFFFF, addr >> 32, 1, off, load, memsz)
    sec = sec.ljust(256, b"\0")
    hdr = EEFH_TAG + bytes(4) + verinfo + bytes(8) + bytes(1712) + bytes(44) + bytes(20)
    hdr += pub + sec + bytes(640) + bytes(64) + bytes(64)
    assert len(pub) == 256 and len(hdr) == HDR
    return hdr + body


def now_timestamp():
    t = datetime.datetime.now(datetime.timezone.utc)
    return struct.pack("<HBBBBBB", t.year, t.month, t.day, t.hour, t.minute, t.second, 0)


def iso_timestamp(s):
    t = datetime.datetime.fromisoformat(s)
    return struct.pack("<HBBBBBB", t.year, t.month, t.day, t.hour, t.minute, t.second, 0)


def parse_eefh(d):
    if d[:4] != EEFH_TAG or len(d) < HDR:
        raise Fail("not an EEFH image")
    tag, _v, _f, fver, itype, _r = struct.unpack_from("<6I", d, PUB)
    y, mo, da, h, mi, s, _ = struct.unpack_from("<HBBBBBB", d, TS[0])
    digest = d[PUB + 36:PUB + 68]
    blen, = struct.unpack_from("<I", d, PUB + 100)
    n, _ef, elo, ehi = struct.unpack_from("<4I", d, SEC)
    regs = []
    for i in range(min(n, 8)):
        alo, ahi, _fl, off, load, memsz = struct.unpack_from("<6I", d, SEC + 64 + 24 * i)
        regs.append((alo | ahi << 32, off, load, memsz))
    body = d[HDR:]
    return dict(size=len(d), eimg=tag == EIMG_TAG, type=itype, file_version=fver, nregions=n, regions=regs,
                entry=elo | ehi << 32, body_len=blen, body_ok=blen == len(body) and hashlib.sha256(body).digest() == digest,
                unsigned=not any(d[172:172 + 1712]), git=d[48:160].split(b"\0")[0].decode(errors="replace"),
                packed=f"{y:04d}-{mo:02d}-{da:02d}T{h:02d}:{mi:02d}:{s:02d}Z")


def check_eefh(c, img, region, ref=None, capacity=None):
    """Structural checks, plus layout equality against the image the card already runs (ref)."""
    n = parse_eefh(img)
    c(n["eimg"], "public image info tag EIMG")
    c(n["type"] == REGION_TYPE[region], f"image type {n['type']} is {region} ({REGION_TYPE[region]})")
    c(n["body_ok"], f"body length {n['body_len']} and SHA-256 match the header")
    c(1 <= n["nregions"] <= 8 and all(o + l <= len(img) - HDR for _a, o, l, _m in n["regions"]), "load regions lie inside the body")
    c(any(a <= n["entry"] < a + m for a, _o, _l, m in n["regions"]), f"entry 0x{n['entry']:x} lies in a load region")
    c(n["unsigned"], "certificate area is zero (unsigned image, like every fleet image)")
    if capacity is not None:
        c(16 + len(img) <= capacity, f"FILE header + image = {16 + len(img)} B fits the {capacity} B reservation")
    if ref is not None:
        r = parse_eefh(ref)
        c(n["entry"] == r["entry"], f"entry 0x{n['entry']:x} equals the running image's 0x{r['entry']:x}")
        c(n["nregions"] == r["nregions"], f"{n['nregions']} load regions, running image has {r['nregions']}")
        if n["regions"] and r["regions"]:
            c(n["regions"][0][0] == r["regions"][0][0], f"region 0 loads at 0x{n['regions'][0][0]:x} like the running image")
    return n


# ---------------------------------------------------------------- 4 MiB flash image

def layout(d, label="image"):
    """Parse both partition tables. Returns ([(half, name, start, size)], table_bytes). Raises Fail."""
    if len(d) != FLASH:
        raise Fail(f"{label} is {len(d)} bytes, not {FLASH}")
    regions, tables = [], b""
    for half in (1, 2):
        b = (half - 1) * HALF
        tag, hsize, psize, _v, risize, count, _r, crc = struct.unpack_from("<8I", d, b)
        if tag != PART_TAG or hsize != 32 or risize != 16 or crc != zlib.crc32(d[b:b + 28]):
            raise Fail(f"{label} half {half}: bad PART header")
        if psize * BLOCK != HALF or not 0 < count <= (BLOCK - 32) // 16:
            raise Fail(f"{label} half {half}: unsupported partition size/count")
        tables += d[b:b + 32 + 16 * count]
        for i in range(count):
            e = d[b + 32 + 16 * i:b + 48 + 16 * i]
            rid, off, size, rcrc = struct.unpack("<4I", e)
            if rcrc != zlib.crc32(e[:12]) or rid not in NAMES or not off or not size or (off + size) * BLOCK > HALF:
                raise Fail(f"{label} half {half}: region entry {i} invalid")
            regions.append((half, NAMES[rid], b + off * BLOCK, size * BLOCK))
    spans = sorted((s, s + n, f"{nm}@{h}") for h, nm, s, n in regions)
    for (s1, e1, a), (s2, _e2, b2) in zip(spans, spans[1:]):
        if s2 < e1:
            raise Fail(f"{label}: regions {a} and {b2} overlap")
    if len({(h, nm) for h, nm, _s, _n in regions}) != len(regions):
        raise Fail(f"{label}: duplicate region")
    return regions, tables


def region_file(d, regions, name, half=1):
    """Content of a region: (FILE payload bytes, reservation start, reservation size)."""
    for h, nm, s, n in regions:
        if h == half and nm == name:
            tag, fsize, flen, fcrc = struct.unpack_from("<4I", d, s)
            if tag != FILE_TAG or fsize != 16 or fcrc != zlib.crc32(d[s:s + 12]) or 16 + flen > n:
                raise Fail(f"{name}@{half}: FILE header invalid")
            return d[s + 16:s + 16 + flen], s, n
    raise Fail(f"no {name} region in half {half}")


def pmic_info(blob):
    """PMIC_FW region payload: 2816-byte wrapper, then SAMD20 image with metadata at 0x100."""
    b = blob[2816:]
    if len(b) < 0x11C:
        return None
    start, ver, boards = struct.unpack_from("<III", b, 0x100)
    h = b[0x10C:0x11C].split(b"\0")[0].decode(errors="replace")
    return dict(version=f"{ver >> 16 & 255}.{ver >> 8 & 255}.{ver & 255}", hash=h, boards=boards, start=start,
                sha256=sha(blob))


def insert(base, regions, name, img, half=1):
    _old, s, n = region_file(base, regions, name, half)
    if 16 + len(img) > n:
        raise Fail(f"{name}@{half}: {16 + len(img)} B do not fit the {n} B reservation")
    hdr = struct.pack("<3I", FILE_TAG, 16, len(img))
    blob = hdr + struct.pack("<I", zlib.crc32(hdr)) + img
    return base[:s] + blob + bytes(n - len(blob)) + base[s + n:]


def verify_only(c, base, cand, img, allow=(("SP_BL2", 1),)):
    """Whole-file proof: cand == base except the allowed reservations, which hold FILE header + img + zeros."""
    rb, tb = layout(base, "base")
    _rc, tc = layout(cand, "candidate")
    c(tb == tc, f"partition headers and all {len(rb)} region entries parse, CRCs valid, identical to the base")
    spans = []
    for name, half in allow:
        got, s, n = region_file(cand, rb, name, half)
        spans.append((s, s + n))
        c(got == img and not any(cand[s + 16 + len(img):s + n]),
          f"{name}@{half}: FILE header + exactly the image ({len(img)} B) + zero tail; {n - 16 - len(img)} B spare")
    spans.sort()
    pos, diff = 0, 0
    for s, e in spans + [(FLASH, FLASH)]:
        if base[pos:s] != cand[pos:s]:
            diff += sum(x != y for x, y in zip(base[pos:s], cand[pos:s]))
        pos = e
    where = ", ".join(f"{nm}@{h}" for nm, h in allow)
    c(diff == 0, f"every byte outside {where} equals the base (PMIC, config, counters, priority, file half 2)"
      if diff == 0 else f"{diff} byte(s) differ outside {where}")


# ---------------------------------------------------------------- commands

def cmd_inspect(a):
    d = read(a.file)
    out = {"file": a.file, "sha256": sha(d), "size": len(d)}
    if d[:4] == b"\x7fELF":
        m, entry, segs = elf_load_segments(d)
        git, var = elf_identity(d)
        out.update(kind="elf", machine=m, riscv=m == 243, entry=hex(entry), git=git, variant=var,
                   segments=[[hex(p), len(b), ms] for p, b, ms in segs])
    elif d[:4] == EEFH_TAG:
        n = parse_eefh(d)
        n["entry"] = hex(n["entry"])
        n["regions"] = [[hex(x[0]), x[1], x[2], x[3]] for x in n["regions"]]
        out.update(kind="eefh", **n)
    elif len(d) == FLASH:
        regions, _t = layout(d)
        out["kind"] = "flash"
        for half in (1, 2):
            h = out[f"half{half}"] = {}
            for hh, nm, s, n in regions:
                if hh != half:
                    continue
                try:
                    payload, _s, _n = region_file(d, regions, nm, half)
                except Fail:
                    h[nm] = {"reservation": n, "file": None}
                    continue
                e = {"reservation": n, "file": len(payload), "sha256": sha(payload)}
                if payload[:4] == EEFH_TAG:
                    p = parse_eefh(payload)
                    e.update(git=p["git"], packed=p["packed"], body_ok=p["body_ok"])
                if nm.startswith("PMIC_FW"):
                    e["pmic"] = pmic_info(payload)
                h[nm] = e
    else:
        raise Fail("unknown file type (expected ELF, EEFH or a 4 MiB flash image)")
    print(json.dumps(out, indent=1))
    return 0


def cmd_pack(a):
    ts = read(a.timestamp_from)[TS[0]:TS[1]] if a.timestamp_from else iso_timestamp(a.timestamp) if a.timestamp else now_timestamp()
    img = pack_eefh(read(a.elf), TYPES[a.type], ts)
    if os.path.exists(a.out):
        raise Fail(f"{a.out} exists")
    with open(a.out, "xb") as f:
        f.write(img)
    n = parse_eefh(img)
    print(f"{a.out}: {len(img)} B type {n['type']} entry 0x{n['entry']:x} git '{n['git']}' sha256 {sha(img)}")
    return 0


def cmd_compose(a):
    c = Checks()
    base = pinned(a.base, a.base_sha256)
    c(True, f"base pinned: {a.base} sha256 {a.base_sha256.lower()}")
    elf = read(a.elf)
    machine, entry, _s = elf_load_segments(elf)
    if not c(machine == 243 and entry == BL2_ENTRY, f"RISC-V ELF entered at 0x{BL2_ENTRY:x}"):
        return 1
    git, var = elf_identity(elf)
    if not c(git is not None, f"ELF carries exactly one BL2 identity string: GIT version: {git} ({var})"):
        return 1
    c(var == a.variant and var in LAB_VARIANTS, f"variant '{var}' is the requested '{a.variant}' (lab cards: production or linux)")
    c(not git.endswith("-dirty") or a.allow_dirty, "built from a clean tree" if not git.endswith("-dirty")
      else "built from a dirty tree (pass --allow-dirty and record the diff)")
    src = None
    if a.src:
        head = subprocess.run(["git", "-C", a.src, "rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip()
        dirty = subprocess.run(["git", "-C", a.src, "status", "--porcelain"], capture_output=True, text=True).stdout
        src = f"{head} dirty_files={len(dirty.splitlines())}"
        c(head and head.startswith(git.removesuffix("-dirty")),
          f"ELF hash {git} matches {a.src} HEAD {head[:12]} (else: stale cmake cache; re-run cmake)")
    regions, _t = layout(base, "base")
    running, _s, n = region_file(base, regions, "SP_BL2", 1)
    ts = read(a.timestamp_from)[TS[0]:TS[1]] if a.timestamp_from else now_timestamp()
    img = pack_eefh(elf, 2, ts)
    check_eefh(c, img, "SP_BL2", ref=running, capacity=n)
    cand = insert(base, regions, "SP_BL2", img, 1)
    verify_only(c, base, cand, img)
    pm = {nm: pmic_info(region_file(base, regions, nm, 1)[0]) for nm in ("PMIC_FW_S0", "PMIC_FW_S1")}
    for nm, p in pm.items():
        c.info(f"{nm}@1 (unchanged from base): PMIC {p['version']} hash {p['hash']} boards 0x{p['boards']:x}")
    if c.failed:
        print(f"RESULT: FAIL ({c.failed} check(s)); nothing written")
        return 1
    os.mkdir(a.out, 0o700)
    for name, data in (("SP_BL2.img", img), ("candidate.bin", cand), ("SP_BL2.running.img", running)):
        with open(os.path.join(a.out, name), "xb") as f:
            f.write(data)
    man = dict(created=datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds"),
               candidate_sha256=sha(cand), base=os.path.abspath(a.base), base_sha256=sha(base),
               elf=os.path.abspath(a.elf), elf_sha256=sha(elf), bl2=f"GIT version: {git} ({var})",
               sp_bl2_img_sha256=sha(img), sp_bl2_img_bytes=len(img), sp_bl2_reservation=n, source=src,
               changed="SP_BL2 in file half 1 only", pmic_half1=pm, etfw_sha256=sha(read(__file__)))
    with open(os.path.join(a.out, "manifest.json"), "x") as f:
        json.dump(man, f, indent=1)
    print(f"RESULT: OK  {a.out}/candidate.bin sha256 {sha(cand)}")
    return 0


def cmd_verify(a):
    c = Checks()
    base = pinned(a.base, a.base_sha256)
    c(True, f"base pinned: sha256 {a.base_sha256.lower()}")
    cand, img = read(a.cand), read(a.img)
    verify_only(c, base, cand, img)
    print(f"RESULT: {'OK' if not c.failed else 'FAIL'}  candidate sha256 {sha(cand)}")
    return 1 if c.failed else 0


def cmd_repro(a):
    """Pack your ELF with the base's own timestamp and compare with the BL2 the base carries."""
    c = Checks()
    base = pinned(a.base, a.base_sha256)
    regions, _t = layout(base, "base")
    ref, _s, _n = region_file(base, regions, "SP_BL2", 1)
    mine = pack_eefh(read(a.elf), 2, ref[TS[0]:TS[1]])
    r, m = parse_eefh(ref), parse_eefh(mine)
    c.info(f"base BL2 '{r['git']}' {len(ref)} B; yours '{m['git']}' {len(mine)} B")
    c(r["git"] == m["git"], "git string equal (else: wrong commit, dirty tree, core.abbrev != 7, or stale cmake cache)")
    if c(len(ref) == len(mine), f"image size equal ({len(mine)} B)"):
        hd = sum(x != y for x, y in zip(ref[:HDR], mine[:HDR]))
        bd = sum(x != y for x, y in zip(ref[HDR:], mine[HDR:]))
        c(hd == 0, f"header identical apart from the pack timestamp ({hd} bytes differ)")
        c(bd == 0, f"all {len(ref) - HDR} loaded bytes identical ({bd} differ)")
    print(f"RESULT: {'OK' if not c.failed else 'FAIL'}")
    return 1 if c.failed else 0


OTA_SEQUENCE = ("All loaded bytes verified OK", "PMIC FW current and new image same, skipping PMIC update",
                "priority counters updated", "Device firmware update completed")
BAD = re.compile(r"fail|error|mismatch|invalid|abort|timeout", re.I)


def trace_strings(data):
    return [s.decode(errors="replace").strip() for s in re.findall(rb"[\x20-\x7e\t]{6,}", data)]


def read_bar0(bdf, off, size):
    """Read-only mapping of BAR0 via sysfs. Needs root. Never writes."""
    path = f"/sys/bus/pci/devices/{bdf}/resource0"
    fd = os.open(path, os.O_RDONLY | os.O_SYNC)
    try:
        pg = off // mmap.PAGESIZE * mmap.PAGESIZE
        m = mmap.mmap(fd, size + off - pg, mmap.MAP_SHARED, mmap.PROT_READ, offset=pg)
        try:
            return bytes(m[off - pg:off - pg + size])
        finally:
            m.close()
    finally:
        os.close(fd)


def cmd_trace(a):
    if a.file:
        data = read(a.file)
    else:
        if not re.fullmatch(r"[0-9a-f]{4}:[0-9a-f]{2}:[0-9a-f]{2}\.[0-7]", a.bdf or ""):
            raise Fail("--bdf must be a full PCI address like 0000:02:00.0 (check it maps to the card you mean)")
        data = read_bar0(a.bdf, int(a.offset, 0), int(a.size, 0))
        if a.save:
            with open(a.save, "xb") as f:
                f.write(data)
    lines = trace_strings(data)
    for ln in lines[-a.lines:]:
        print(ln[:200])
    if not a.check_ota:
        return 0
    c = Checks()
    pos = 0
    for want in OTA_SEQUENCE:
        if want.startswith("PMIC FW current") and a.allow_pmic_update:
            continue
        hit = next((i for i in range(pos, len(lines)) if want in lines[i]), None)
        c(hit is not None, f"trace has '{want}'" + (" in order" if pos else ""))
        pos = hit + 1 if hit is not None else pos
    bad = [ln for ln in lines if BAD.search(ln)]
    c(not bad, "no failure/error lines" if not bad else f"suspicious lines: {bad[:3]}")
    if a.before:
        pre = read(a.before)
        i, j = data.rfind(OTA_SEQUENCE[0].encode()), data.rfind(OTA_SEQUENCE[-1].encode())
        stale = i >= 0 and j > i and pre[i:j + 64] == data[i:j + 64]
        c(not stale and pre != data, "OTA lines are new since --before dump" if not stale and pre != data
          else "trace unchanged since the --before dump: these lines are from an earlier OTA")
    pm = [ln for ln in lines if "PMIC" in ln and "new image" not in ln and "skipping" not in ln
          and "git hash" not in ln and "Initiating" not in ln]
    if pm and not a.allow_pmic_update:
        c(False, f"PMIC lines other than the skip path (PMIC may have been programmed): {pm[:3]}")
    print(f"RESULT: {'OK' if not c.failed else 'FAIL'}")
    return 1 if c.failed else 0


def main(argv=None):
    ap = argparse.ArgumentParser(prog="etfw.py", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sp = ap.add_subparsers(dest="cmd", required=True)
    p = sp.add_parser("inspect"); p.add_argument("file"); p.set_defaults(fn=cmd_inspect)
    p = sp.add_parser("pack"); p.add_argument("elf"); p.add_argument("out")
    p.add_argument("--type", default="bl2", choices=sorted(TYPES))
    g = p.add_mutually_exclusive_group(); g.add_argument("--timestamp-from"); g.add_argument("--timestamp")
    p.set_defaults(fn=cmd_pack)
    p = sp.add_parser("compose")
    for x in ("--base", "--base-sha256", "--elf", "--out"):
        p.add_argument(x, required=True)
    p.add_argument("--variant", default="production"); p.add_argument("--src"); p.add_argument("--allow-dirty", action="store_true")
    p.add_argument("--timestamp-from", help="reuse the pack timestamp of an existing EEFH (reproduce an old candidate)")
    p.set_defaults(fn=cmd_compose)
    p = sp.add_parser("verify")
    for x in ("--base", "--base-sha256", "--cand", "--img"):
        p.add_argument(x, required=True)
    p.set_defaults(fn=cmd_verify)
    p = sp.add_parser("repro")
    for x in ("--base", "--base-sha256", "--elf"):
        p.add_argument(x, required=True)
    p.set_defaults(fn=cmd_repro)
    p = sp.add_parser("trace"); g = p.add_mutually_exclusive_group(required=True)
    g.add_argument("--bdf"); g.add_argument("--file")
    p.add_argument("--offset", default="0x400000"); p.add_argument("--size", default="0x2000"); p.add_argument("--save")
    p.add_argument("--lines", type=int, default=40); p.add_argument("--check-ota", action="store_true")
    p.add_argument("--allow-pmic-update", action="store_true")
    p.add_argument("--before", help="dump taken before the OTA; fails if the OTA lines were already there")
    p.set_defaults(fn=cmd_trace)
    a = ap.parse_args(argv)
    if getattr(a, "out", None) and a.cmd == "compose" and os.path.exists(a.out):
        print(f"FAIL  {a.out} exists; use a new directory"); return 1
    try:
        return a.fn(a)
    except (Fail, OSError) as e:
        print(f"FAIL  {e}\nRESULT: FAIL")
        return 1


if __name__ == "__main__":
    sys.exit(main())

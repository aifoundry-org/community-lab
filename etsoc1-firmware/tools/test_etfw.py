#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Offline tests for etfw.py on synthetic ELF / EEFH / flash images. Run: python3 test_etfw.py"""
import contextlib, io, os, struct, sys, tempfile, unittest, zlib

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import etfw  # noqa: E402


def verinfo(git=b"abc1234"):
    v = b"EVPT" + struct.pack("<I", 0x00160000) + git.ljust(32, b"\0") + git.ljust(112, b"\0")
    return v + bytes(152 - len(v)) + b"EVET"


def make_elf(entry=etfw.BL2_ENTRY, variant=b"production", git=b"abc1234", code_size=1000, extra=b""):
    """ELF64 RISC-V with a code segment and a data segment holding version info and the BL2 identity."""
    code = bytes(range(256)) * (code_size // 256) + extra
    data = verinfo(git) + b"GIT version: " + git + b" (" + variant + b")\n\0"
    segs = [(entry, code, len(code)), (0x40480000, data, len(data) + 64)]
    ph_off, ph_size = 64, 56
    off = ph_off + ph_size * len(segs)
    phdrs, blobs = b"", b""
    for paddr, blob, memsz in segs:
        phdrs += struct.pack("<IIQQQQQQ", 1, 5, off + len(blobs), paddr, paddr, len(blob), memsz, 8)
        blobs += blob
    ident = b"\x7fELF" + bytes([2, 1, 1]) + bytes(9)
    hdr = ident + struct.pack("<HHIQQQIHHHHHH", 2, 243, 1, entry, ph_off, 0, 0, 64, ph_size, len(segs), 64, 0, 0)
    return hdr + phdrs + blobs


REGIONS = [(1, 1, 1), (3, 2, 1), (9, 3, 40), (23, 43, 20), (24, 63, 20)]   # (id, offset blocks, size blocks)


def file_blob(payload):
    h = struct.pack("<3I", etfw.FILE_TAG, 16, len(payload))
    return h + struct.pack("<I", zlib.crc32(h)) + payload


def pmic_blob(h=b"e7229d72"):
    b = bytearray(2816 + 0x200)
    struct.pack_into("<III", b, 2816 + 0x100, 0x2000, 0x010500, 0)
    b[2816 + 0x10C:2816 + 0x10C + len(h)] = h
    return bytes(b)


def make_flash(bl2_img):
    d = bytearray(b"\xff" * etfw.FLASH)
    for half in (0, 1):
        b = half * etfw.HALF
        hdr = struct.pack("<7I", etfw.PART_TAG, 32, 512, 1, 16, len(REGIONS), 0)
        d[b:b + 32] = hdr + struct.pack("<I", zlib.crc32(hdr))
        for i, (rid, off, size) in enumerate(REGIONS):
            e = struct.pack("<3I", rid, off, size)
            d[b + 32 + 16 * i:b + 48 + 16 * i] = e + struct.pack("<I", zlib.crc32(e))
            content = {9: bl2_img, 23: pmic_blob(), 24: pmic_blob()}.get(rid, bytes([rid]) * 64)
            blob = file_blob(content)
            s = b + off * etfw.BLOCK
            d[s:s + size * etfw.BLOCK] = blob + bytes(size * etfw.BLOCK - len(blob))
    return bytes(d)


TS = struct.pack("<HBBBBBB", 2026, 10, 8, 4, 25, 20, 0)


class Base(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.t = self.dir.name
        self.base_elf = make_elf()
        self.base = make_flash(etfw.pack_eefh(self.base_elf, 2, TS))
        self.base_path = self.write("base.bin", self.base)
        self.base_sha = etfw.sha(self.base)

    def tearDown(self):
        self.dir.cleanup()

    def write(self, name, data):
        p = os.path.join(self.t, name)
        with open(p, "wb") as f:
            f.write(data)
        return p

    def run_cli(self, *argv):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            rc = etfw.main(list(argv))
        return rc, out.getvalue()

    def compose(self, elf, *extra, sha=None):
        e = self.write("new.elf", elf)
        out = os.path.join(self.t, "out")
        return self.run_cli("compose", "--base", self.base_path, "--base-sha256", sha or self.base_sha,
                            "--elf", e, "--out", out, *extra), out


class TestImage(Base):
    def test_pack_is_deterministic_and_parses(self):
        a, b = etfw.pack_eefh(self.base_elf, 2, TS), etfw.pack_eefh(self.base_elf, 2, TS)
        self.assertEqual(a, b)
        n = etfw.parse_eefh(a)
        self.assertTrue(n["body_ok"] and n["eimg"] and n["unsigned"])
        self.assertEqual((n["type"], n["entry"], n["nregions"], n["git"]), (2, etfw.BL2_ENTRY, 2, "abc1234"))
        self.assertEqual(n["packed"], "2026-10-08T04:25:20Z")
        self.assertEqual(n["regions"][0][2] % 128, 0)

    def test_only_timestamp_depends_on_pack_time(self):
        a = etfw.pack_eefh(self.base_elf, 2, TS)
        b = etfw.pack_eefh(self.base_elf, 2, bytes(8))
        self.assertEqual([i for i in range(len(a)) if a[i] != b[i]], [i for i in range(*etfw.TS) if a[i] != b[i]])

    def test_identity(self):
        self.assertEqual(etfw.elf_identity(make_elf(variant=b"linux")), ("abc1234", "linux"))
        with self.assertRaises(etfw.Fail):
            etfw.elf_load_segments(b"EEFH" + bytes(100))

    def test_layout_rejects_bad_crc(self):
        bad = bytearray(self.base)
        bad[etfw.HALF + 40] ^= 1
        with self.assertRaises(etfw.Fail):
            etfw.layout(bytes(bad))


class TestCompose(Base):
    def test_ok_and_verify(self):
        (rc, out), d = self.compose(make_elf(code_size=3000), "--timestamp-from", self.base_path)
        self.assertEqual(rc, 0, out)
        cand = open(os.path.join(d, "candidate.bin"), "rb").read()
        img = os.path.join(d, "SP_BL2.img")
        rc, out = self.run_cli("verify", "--base", self.base_path, "--base-sha256", self.base_sha,
                               "--cand", os.path.join(d, "candidate.bin"), "--img", img)
        self.assertEqual(rc, 0, out)
        self.assertEqual(cand[etfw.HALF:], self.base[etfw.HALF:])       # file half 2 untouched
        self.assertTrue(os.path.exists(os.path.join(d, "manifest.json")))

    def refused(self, elf, *extra, sha=None, why=""):
        (rc, out), d = self.compose(elf, *extra, sha=sha)
        self.assertEqual(rc, 1, out)
        self.assertFalse(os.path.exists(os.path.join(d, "candidate.bin")), out)
        self.assertIn(why, out)
        return out

    def test_refusals(self):
        self.refused(make_elf(), sha="0" * 64, why="pinned")
        self.refused(make_elf(variant=b"fast-boot"), why="variant")
        self.refused(make_elf(variant=b"linux"), why="variant")               # linux must be asked for
        self.refused(make_elf(git=b"abc1234-dirty"), why="dirty")
        self.refused(make_elf(entry=0x40000000), why="0x40400000")
        self.refused(make_elf(code_size=200000), why="reservation")

    def test_linux_when_asked_and_dirty_when_allowed(self):
        (rc, out), _d = self.compose(make_elf(variant=b"linux", git=b"abc1234-dirty"), "--variant", "linux", "--allow-dirty")
        self.assertEqual(rc, 0, out)

    def test_out_must_not_exist(self):
        os.mkdir(os.path.join(self.t, "out"))
        (rc, out), _d = self.compose(make_elf())
        self.assertEqual(rc, 1, out)


class TestVerifyRepro(Base):
    def cand(self):
        img = etfw.pack_eefh(make_elf(code_size=2000), 2, TS)
        r, _t = etfw.layout(self.base)
        return img, etfw.insert(self.base, r, "SP_BL2", img)

    def verify(self, cand, img):
        return self.run_cli("verify", "--base", self.base_path, "--base-sha256", self.base_sha,
                            "--cand", self.write("c.bin", cand), "--img", self.write("i.img", img))

    def test_catches_changes_elsewhere(self):
        img, cand = self.cand()
        self.assertEqual(self.verify(cand, img)[0], 0)
        for off in (43 * etfw.BLOCK + 3000, etfw.HALF + 9 * etfw.BLOCK, etfw.FLASH - 1):  # PMIC, half 2, tail
            c = bytearray(cand)
            c[off] ^= 0x55
            rc, out = self.verify(bytes(c), img)
            self.assertEqual(rc, 1, out)
        rc, _ = self.verify(cand, img[:-1] + b"\x01")
        self.assertEqual(rc, 1)

    def test_repro(self):
        rc, out = self.run_cli("repro", "--base", self.base_path, "--base-sha256", self.base_sha,
                               "--elf", self.write("same.elf", self.base_elf))
        self.assertEqual(rc, 0, out)
        rc, out = self.run_cli("repro", "--base", self.base_path, "--base-sha256", self.base_sha,
                               "--elf", self.write("other.elf", make_elf(extra=b"x")))
        self.assertEqual(rc, 1, out)


GOOD = ["[ETFP] Programming target (2097152 bytes) ...", "[ETFP] All loaded bytes verified OK!",
        "[ETFP] Initiating PMIC FW update...", "[ETFP] PMIC FW new image hash: e7229d72",
        "[ETFP] PMIC FW (active slot 0x1) git hash: e722",
        "[ETFP] PMIC FW current and new image same, skipping PMIC update.",
        "flash_fs_swap_primary_boot_partition: priority counters updated!",
        "[ETFP] Device firmware update completed after 16 seconds"]


class TestTrace(Base):
    def check(self, lines, *extra):
        blob = b"\0".join(x.encode() for x in lines) + bytes(64)
        return self.run_cli("trace", "--file", self.write("t.bin", blob), "--check-ota", *extra)[0]

    def test_ota_sequence(self):
        self.assertEqual(self.check(GOOD), 0)
        self.assertEqual(self.check(GOOD[:-1]), 1)                                   # no completion
        self.assertEqual(self.check(GOOD[:5] + GOOD[6:]), 1)                         # PMIC not skipped
        self.assertEqual(self.check(GOOD[:5] + ["[ETFP] Programming PMIC slot 0"] + GOOD[6:], "--allow-pmic-update"), 0)
        self.assertEqual(self.check(GOOD[:2] + ["[ETFP] Verify failed at 0x1000"] + GOOD[2:]), 1)
        self.assertEqual(self.check(GOOD[:2] + ["[ETFP] PMIC FW programming slot 0"] + GOOD[2:]), 1)
        self.assertEqual(self.check(list(reversed(GOOD))), 1)                        # wrong order

    def test_before(self):
        blob = b"\0".join(x.encode() for x in GOOD) + bytes(64)
        pre = self.write("pre.bin", blob)
        self.assertEqual(self.check(GOOD, "--before", pre), 1)                           # stale: same lines
        self.assertEqual(self.check(GOOD, "--before", self.write("empty.bin", bytes(len(blob)))), 0)

    def test_bdf_must_be_full(self):
        rc, out = self.run_cli("trace", "--bdf", "02:00.0")
        self.assertEqual(rc, 1, out)


if __name__ == "__main__":
    unittest.main(verbosity=1)

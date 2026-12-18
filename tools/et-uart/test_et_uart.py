#!/usr/bin/env python3
"""Offline tests for et-uart: the cleaner, config and console detection, and (with tmux) a real session
reading a pty in place of a UART: show, mark, wait, exclusive open, reopen after the device goes away."""
import importlib.machinery, importlib.util, os, shutil, subprocess, sys, tempfile, time, unittest

HERE = os.path.dirname(os.path.abspath(__file__))
TOOL = os.path.join(HERE, "et-uart")
_l = importlib.machinery.SourceFileLoader("et_uart", TOOL)
eu = importlib.util.module_from_spec(importlib.util.spec_from_loader("et_uart", _l))
_l.exec_module(eu)


class Cleaner(unittest.TestCase):
    def test_lines_stamps_and_control(self):
        c = eu.Cleaner(clock=lambda: "T ")
        self.assertEqual(c.feed(b"ab\r\ncd"), "T ab\nT cd")
        self.assertEqual(c.feed(b"e\x1b[31m\x07\n\n"), "e^[[31m^G\n\n")      # no stamp on empty lines
        self.assertEqual(c.feed("\u00e9".encode()[:1]), "")                   # split UTF-8 waits
        self.assertEqual(c.feed("\u00e9".encode()[1:] + b"\xff\x85"), "T \u00e9\ufffd\ufffd")
        self.assertTrue(c.line("x").startswith("\n[et-uart "))               # own lines start a line

    def test_no_stamp(self):
        self.assertEqual(eu.Cleaner(stamp=False).feed(b"a\nb"), "a\nb")


class Config(unittest.TestCase):
    def test_parse(self):
        self.assertEqual(eu.parse_conf("# c\ncard0-sp /dev/ttyUSB1\nbvf /dev/ttyUSB0 921600  # x\n"),
                         [("card0-sp", "/dev/ttyUSB1", 115200), ("bvf", "/dev/ttyUSB0", 921600)])
        for bad in ("Card /dev/x", "a b", "a /dev/x 1234", "a /dev/x\na /dev/y", "a /dev/x 1 2"):
            self.assertRaises(ValueError, eu.parse_conf, bad)

    def test_parse_sniff(self):
        self.assertEqual(eu.parse_conf("bvf /dev/serial/by-id/x sniff\n"), [("bvf", "/dev/serial/by-id/x", "sniff")])
        self.assertRaises(ValueError, eu.parse_conf, "bvf /dev/x snif\n")

    def test_detect(self):
        with tempfile.TemporaryDirectory() as d:
            byp, cls = os.path.join(d, "by-path"), os.path.join(d, "class")
            os.makedirs(byp)
            def port(usb, prod, intf, tty):
                dev = os.path.join(d, "devices", usb)
                p = os.path.join(dev, f"{usb}:1.{intf}", tty)
                os.makedirs(p)
                with open(os.path.join(dev, "product"), "w") as f:
                    f.write(prod + "\n")
                with open(os.path.join(dev, f"{usb}:1.{intf}", "bInterfaceNumber"), "w") as f:
                    f.write(f"{intf:02x}\n")
                os.makedirs(os.path.join(cls, tty))
                os.symlink(p, os.path.join(cls, tty, "device"))
                open(os.path.join(d, tty), "w").close()
                for v in ("usb", "usbv2"):
                    os.symlink(os.path.join(d, tty), os.path.join(byp, f"pci-0:14.0-{v}-0:{usb[2:]}:1.{intf}-port0"))
            port("1-8", "FT232R USB UART", 0, "ttyUSB0")                      # e.g. the BeagleV-Fire console
            for i in range(4):
                port("1-5", "Quad RS232-HS", i, f"ttyUSB{i + 1}")
            got = eu.detect(cls, byp)
            self.assertEqual([n for n, _ in got], ["card0-pmic", "card0-sp", "card0-mm", "card0-maxion"])
            self.assertTrue(all("-usb-0:5:1." in p for _, p in got))
            for i in range(4):
                port("1-6", "Quad RS232-HS", i, f"ttyUSB{i + 5}")
            self.assertEqual(eu.detect(cls, byp), [])                          # two adapters: needs a config

    def test_after_mark(self):
        L = ["x", "[et-uart 1] mark: a: one", "y", "[et-uart 2] mark: a: two", "z"]
        self.assertEqual(eu.after_mark(L, "one"), ["y", "[et-uart 2] mark: a: two", "z"])
        self.assertEqual(eu.after_mark(L, "a:"), ["z"])
        self.assertIsNone(eu.after_mark(L, "three"))


@unittest.skipUnless(shutil.which("tmux"), "tmux not installed")
class Live(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.master, slave = os.openpty()
        self.tty = os.ttyname(slave)
        os.close(slave)
        with open(os.path.join(self.d, "conf"), "w") as f:
            f.write(f"t0 {self.tty}\nmissing /dev/et-uart-test-none\n")
        self.env = dict(os.environ, ET_UART_SOCKET=os.path.join(self.d, "s", "tmux.sock"),
                        ET_UART_CONF=os.path.join(self.d, "conf"), ET_UART_USER=os.environ.get("USER") or
                        __import__("pwd").getpwuid(os.getuid()).pw_name)
        self.env.pop("SUDO_UID", None)
        self.env["SHELL"] = "/bin/false"                  # like the service user's nologin shell
        self.run_ok("start")

    def tearDown(self):
        self.call("stop")
        if self.master is not None:
            os.close(self.master)
        shutil.rmtree(self.d)

    def call(self, *args):
        return subprocess.run([sys.executable, TOOL, *args], env=self.env, capture_output=True, text=True, timeout=30)

    def run_ok(self, *args):
        r = self.call(*args)
        self.assertEqual(r.returncode, 0, r.stderr)
        return r.stdout

    def until(self, name, text, t=5):
        end = time.time() + t
        while time.time() < end:
            out = self.run_ok("show", name)
            if text in out:
                return out
            time.sleep(0.1)
        self.fail(f"{text!r} not in {name}: {out!r}")

    def test_capture_mark_wait(self):
        self.until("t0", "reading " + self.tty)
        os.write(self.master, b"BL2 GIT version: 1234abc (linux)\r\n>")
        out = self.until("t0", "> ")
        self.assertRegex(out, r"\d\d:\d\d:\d\d\.\d\d\d BL2 GIT version: 1234abc \(linux\)\n")
        self.run_ok("mark", "before reset 1")
        self.until("t0", "mark: ")
        os.write(self.master, b"\r\nSP Device Ready\r\n")
        since = self.run_ok("show", "t0", "--since", "before reset 1")
        self.assertIn("SP Device Ready", since)
        self.assertNotIn("GIT version", since)
        self.assertTrue(self.run_ok("wait", "t0", "Device Ready", "--since", "before reset 1", "--timeout", "5")
                        .rstrip().endswith(" SP Device Ready"))
        self.assertEqual(self.call("wait", "t0", "Device Ready", "--timeout", "1").returncode, 1)   # only new lines count
        self.assertIn("cannot open /dev/et-uart-test-none", self.run_ok("show", "missing"))
        st = self.run_ok("status")
        self.assertIn("t0", st); self.assertIn("missing", st)
        self.assertEqual(self.call("show", "nope").returncode, 2)

    def test_exclusive(self):
        self.until("t0", "reading " + self.tty)
        if os.geteuid() == 0:
            self.skipTest("root may open past TIOCEXCL")
        with self.assertRaises(OSError) as e:
            os.open(self.tty, os.O_RDONLY | os.O_NOCTTY)
        self.assertEqual(e.exception.errno, 16)                            # EBUSY

    def test_device_goes_away(self):
        self.until("t0", "reading " + self.tty)
        os.close(self.master); self.master = None                         # like unplugging the adapter
        out = self.until("t0", "reopening")
        self.until("t0", "retrying")
        self.assertIn("ok", self.run_ok("status"))                         # the reader keeps going


class Sniff(unittest.TestCase):
    USB = dict(bus=1, devnum=2, ep=0x81, mps=64)

    def event(self, data, typ="C", ep=0x81, dev=2, bus=1, status=0, flag_data=0):
        return eu.MON_HDR.pack(7, ord(typ), 3, ep, dev, bus, 0, flag_data, 0, 0, status, len(data), len(data),
                               bytes(8)) + data

    def test_strips_ftdi_status_per_packet(self):
        pkt1 = b"\x01\x60" + b"a" * 62
        pkt2 = b"\x01\x60" + b"bc\n"
        self.assertEqual(eu.ftdi_payload(self.event(pkt1 + pkt2), self.USB), b"a" * 62 + b"bc\n")
        self.assertEqual(eu.ftdi_payload(self.event(b"\x01\x60"), self.USB), b"")     # idle poll

    def test_ignores_other_events(self):
        d = b"\x01\x60hi"
        for kw in (dict(typ="S"), dict(ep=0x02), dict(ep=0x83), dict(dev=3), dict(bus=2), dict(status=-2),
                   dict(flag_data=ord("<"))):
            self.assertIsNone(eu.ftdi_payload(self.event(d, **kw), self.USB), kw)
        self.assertIsNone(eu.ftdi_payload(b"short", self.USB))

    def test_usb_of_tty(self):
        with tempfile.TemporaryDirectory() as t:
            dev = f"{t}/devices/usb1/1-8"; intf = f"{dev}/1-8:1.0"
            for p, v in ((f"{dev}/busnum", "1\n"), (f"{dev}/devnum", "2\n"), (f"{intf}/ep_02/direction", "out\n"),
                         (f"{intf}/ep_02/type", "Bulk\n"), (f"{intf}/ep_81/direction", "in\n"),
                         (f"{intf}/ep_81/type", "Bulk\n"), (f"{intf}/ep_81/wMaxPacketSize", "0040\n")):
                os.makedirs(os.path.dirname(p), exist_ok=True); open(p, "w").write(v)
            os.makedirs(f"{intf}/ttyUSB0"); os.makedirs(f"{t}/drivers/ftdi_sio"); os.makedirs(f"{t}/class/tty/ttyUSB0")
            os.symlink(f"{t}/drivers/ftdi_sio", f"{intf}/driver")
            os.symlink(f"{intf}/ttyUSB0", f"{t}/class/tty/ttyUSB0/device")   # the usb-serial port; its parent is the interface
            u = eu.usb_of_tty("/dev/ttyUSB0", sysfs=t)
            self.assertEqual((u["port"], u["bus"], u["devnum"], u["ep"], u["mps"]), ("1-8", 1, 2, 0x81, 64))
            os.remove(f"{intf}/driver"); os.makedirs(f"{t}/drivers/pl2303"); os.symlink(f"{t}/drivers/pl2303", f"{intf}/driver")
            self.assertRaises(OSError, eu.usb_of_tty, "/dev/ttyUSB0", sysfs=t)


if __name__ == "__main__":
    unittest.main()


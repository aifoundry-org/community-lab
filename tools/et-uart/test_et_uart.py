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


if __name__ == "__main__":
    unittest.main()

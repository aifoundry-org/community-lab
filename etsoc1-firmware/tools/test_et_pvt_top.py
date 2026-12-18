#!/usr/bin/env python3
"""Offline tests for et-pvt-top: wire format against et-platform's device-api, no card needed."""
import ctypes, importlib.machinery, importlib.util, os, struct, unittest

HERE = os.path.dirname(os.path.abspath(__file__))
_loader = importlib.machinery.SourceFileLoader("et_pvt_top", os.path.join(HERE, "et-pvt-top"))
_spec = importlib.util.spec_from_loader("et_pvt_top", _loader)
pvt = importlib.util.module_from_spec(_spec)
_loader.exec_module(pvt)


class FakeDev(pvt.Dev):
    """Dev without a card: PUSH_SQ records the command, POP_CQ returns a canned response."""

    def __init__(self, responses):
        self.tag, self.rsp_max = 1, 512
        self.sent, self.responses = [], list(responses)
        self.ep = type("EP", (), {"poll": lambda _self, t: True})()

    def _ioctl(self, req, obj):
        if req == pvt.IOCTL_PUSH_SQ:
            self.sent.append(ctypes.string_at(obj.cmd, obj.size))
        elif req == pvt.IOCTL_POP_CQ:
            r = self.responses.pop(0)(self.sent[-1])
            ctypes.memmove(obj.rsp, r, len(r))
        else:
            raise AssertionError(hex(req))


def response(cmd, group, first, stride, entries, fault=0, tag=None, msg=74, tsres=0):
    """device_mgmt_pvt_samples_rsp_t: rsp_hdr(8) latency(i64) status(i32) pad(4), pvt_samples_t."""
    _, ctag, _, _ = struct.unpack_from("<HHHH", cmd)
    words = [w for e in entries for w in e]
    body = struct.pack("<BBBBBB2xQ", group, first, len(entries), stride, 34, tsres, fault)
    body += struct.pack(f"<{len(words)}H", *words)
    return struct.pack("<HHHH", 24 + len(body), ctag if tag is None else tag, msg, 0) + \
        struct.pack("<qi4x", 41, 0) + body


class WireFormat(unittest.TestCase):
    def test_ioctl_numbers(self):
        # et-driver/et_ioctl.h: magic 0xE7, PUSH_SQ = _IOW(6, struct cmd_desc), POP_CQ = _IOWR(7, struct rsp_desc)
        self.assertEqual(ctypes.sizeof(pvt.cmd_desc), 16)
        self.assertEqual(ctypes.sizeof(pvt.rsp_desc), 16)
        self.assertEqual(pvt.IOCTL_PUSH_SQ, 0x4010E706)
        self.assertEqual(pvt.IOCTL_POP_CQ, 0xC010E707)

    def test_request_bytes(self):
        d = FakeDev([lambda c: response(c, 0, 0, 3, [[1794, 1800, 1790]])])
        d.request(pvt.G_TS, 0, 34)
        # dev_mgmt_cmd_header_t (size, tag, msg 74, flags) + pvt_samples_req_t (group, first, count, pad[5])
        self.assertEqual(d.sent[0], struct.pack("<HHHHBBB5x", 16, 1, 74, 0, 0, 0, 34))

    def test_parse_and_stale_response(self):
        d = FakeDev([lambda c: response(c, 0, 0, 3, [[9, 9, 9]], tag=999),   # someone else's: dropped
                     lambda c: response(c, 0, 0, 3, [[1794, 1800, 1790], [1805, 1810, 1800]], fault=2)])
        r = d.request(pvt.G_TS, 0, 34)
        self.assertEqual((r["status"], r["lat_us"], r["count"], r["stride"], r["fault"]), (0, 41, 2, 3, 2))
        self.assertEqual(r["entries"], [[1794, 1800, 1790], [1805, 1810, 1800]])

    def test_ts_conversion(self):
        # device_mgmt_api_spec.h PVT_SAMPLE_GROUP_MINSHIRE_TS: degC = (57400 + 249400*code/4096 - 124700)/1000
        for code in (0, 1794, 4095):
            self.assertAlmostEqual(pvt.ts_degc(code), (57400 + 249400 * code / 4096 - 124700) / 1000)
        self.assertAlmostEqual(pvt.ts_degc(1794), 41.93, places=2)  # aifoundry2 card0, 2026-12-18
        self.assertAlmostEqual(pvt.ts_degc(1794 >> 2, 1), pvt.ts_degc(1794 & ~3), places=6)  # 10-bit codes


if __name__ == "__main__":
    unittest.main()

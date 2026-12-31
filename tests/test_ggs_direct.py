"""Run: uv run --with bleak python -m unittest discover -s tests

The firmware tests need the official files next to ggs_direct.py or in the folder GGS_OFFICIAL, else they are skipped.
"""
import asyncio
import contextlib
import hashlib
import io
import json
import os
import socket
import struct
import sys
import threading
import time
import types
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import ggs_direct as tool
from ggs_ble.protocol import Reassembler, build_frames

FOLDER = Path(os.environ.get("GGS_OFFICIAL") or Path(tool.__file__).parent)
OFFICIAL = FOLDER / tool.CONTROLLER.file
needs_file = unittest.skipUnless(all((FOLDER / p.file).exists() for p in tool.PRODUCTS), "official firmware files not present")


def quiet(call, *args, **kw):
    out = io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
        result = call(*args, **kw)
    return result, out.getvalue()


class Address(unittest.TestCase):
    def test_accepts_lan_and_vpn(self):
        for good in ("192.168.1.10", "10.0.0.2", "100.64.0.1", "homeassistant.local", "ha.local"):
            tool.check_address(good, 8000)

    def test_rejects(self):
        for bad, port in (("999.1.1.1", 8000), ("ha.example", 8000), ("-ha.local", 8000), ("a b.local", 8000),
                          ("my-home-assistant-server.local", 8000), ("", 8000), ("127.0.0.1", 8000),
                          ("0.0.0.0", 8000), ("224.0.0.1", 8000), ("192.168.1.10", 0), ("192.168.1.10", 65536)):
            with self.assertRaises(tool.ToolError, msg=bad):
                tool.check_address(bad, port)


    def test_web_port_is_refused(self):
        with self.assertRaisesRegex(tool.ToolError, "web page"):
            tool.check_address("192.168.1.10", 8123)

    def test_pasted_forms(self):
        with mock.patch.object(tool.socket, "gethostbyname", return_value="192.168.1.10") as lookup:
            for text in ("192.168.1.10", " 192.168.1.10 ", "192.168.1.10:8123", "192.168.1.10:8000",
                         "http://192.168.1.10:8123/lovelace/0", "https://192.168.1.10"):
                self.assertEqual(quiet(tool.read_address, text, 8000)[0], "192.168.1.10", text)
            lookup.assert_not_called()
            address, output = quiet(tool.read_address, "http://HomeAssistant.local:8123", 8000)
            self.assertEqual(address, "homeassistant.local")
            self.assertIn("Port 8123 is ignored", output)
            lookup.assert_called_once_with("homeassistant.local")
            self.assertEqual(quiet(tool.read_address, "", 8000)[0], "homeassistant.local")  # just Enter
            self.assertEqual(quiet(tool.read_address, "ha.fritz.box", 8000)[0], "192.168.1.10")

    def test_unusable_text(self):
        with mock.patch.object(tool.socket, "gethostbyname", side_effect=OSError):
            for text in ("", "999.1.1.1", "no such host", "nothere.local"):
                with self.assertRaises(tool.ToolError, msg=text):
                    quiet(tool.read_address, text, 8000)


class Firmware(unittest.TestCase):
    def test_rejects_other_files(self):
        with self.assertRaises(tool.ToolError):
            tool.patch(b"\xe9" + bytes(1000), "192.168.1.10")

    @needs_file
    def test_rejects_a_single_changed_byte(self):
        image = bytearray(OFFICIAL.read_bytes())
        image[123456] ^= 1
        with self.assertRaises(tool.ToolError):
            tool.patch(bytes(image), "192.168.1.10")

    @needs_file
    def test_same_input_gives_the_same_file(self):
        image = tool.patch(OFFICIAL.read_bytes(), "192.168.1.10")
        self.assertEqual(hashlib.sha256(image).hexdigest(),
                         "82653b0d7d69c4e6e9afac003b66a6359592ba54dc1b37d7473d423a79d8db5a")

    @needs_file
    def test_plug(self):
        plug = (FOLDER / tool.PLUG.file).read_bytes()
        image = tool.patch(plug, "192.168.1.10", product=tool.PLUG)
        self.assertEqual(hashlib.sha256(image).hexdigest(), "b01112c62d399705408aae0bd5fcf4ee4f7692fa958fb669f70cd5c39063102f")
        for product, other in ((tool.PLUG, OFFICIAL.read_bytes()), (tool.CONTROLLER, plug)):
            with self.assertRaises(tool.ToolError):  # never the firmware of the other device
                tool.patch(other, "192.168.1.10", product=product)

    @needs_file
    def test_only_the_documented_places_change(self):
        for product in tool.PRODUCTS:
            old = (FOLDER / product.file).read_bytes()
            new = tool.patch(old, "192.168.168.168", 65535, product)
            self.assertEqual((len(old), len(new)), (product.size, product.size))
            self.assertIn(b"mqtts://192.168.168.168:65535\0", new)
            self.assertNotIn(tool.DEFAULT_URI, new)
            allowed = set()
            for text in (tool.DEFAULT_URI, tool.SPARE_TEXT):
                allowed.update(range(old.index(text), old.index(text) + len(text)))
            allowed.update(range(len(old) - 33, len(old)))  # checksum and SHA-256
            rest = [i for i, (a, b) in enumerate(zip(old, new)) if a != b and i not in allowed]
            self.assertTrue(rest and rest[-1] - rest[0] < 4, rest)  # one pointer: verification.common_name

    @needs_file
    def test_name_fits(self):
        new = tool.patch(OFFICIAL.read_bytes(), "homeassistant.local")
        self.assertIn(b"mqtts://homeassistant.local:8000\0", new)

    @needs_file
    def test_checksum_and_hash_are_valid(self):
        for product in tool.PRODUCTS:
            new = tool.patch((FOLDER / product.file).read_bytes(), "homeassistant.local", product=product)
            checksum, pos = 0xEF, 24
            for _ in range(new[1]):
                size = struct.unpack_from("<I", new, pos + 4)[0]
                for value in new[pos + 8:pos + 8 + size]:
                    checksum ^= value
                pos += 8 + size
            self.assertEqual(new[-33], checksum)
            self.assertEqual(new[-32:], hashlib.sha256(new[:-32]).digest())

    def test_changes(self):
        self.assertEqual(tool.changes(b"aaaaaaaaaaaaaaaaaaaa", b"abbaaaaaaaaaaaaaaaab"), [(1, 2), (19, 1)])
        self.assertEqual(tool.changes(b"same", b"same"), [])


class Server(unittest.TestCase):
    def test_file_range_and_nothing_else(self):
        content = os.urandom(50000)
        with tool.FileServer(content, "127.0.0.1") as server:
            part = urllib.request.urlopen(urllib.request.Request(server.url, headers={"Range": "bytes=100-199"}))
            self.assertEqual((part.status, part.read()), (206, content[100:200]))
            self.assertFalse(server.done.is_set())
            self.assertEqual(urllib.request.urlopen(server.url).read(), content)
            self.assertTrue(server.done.wait(2))
            with self.assertRaises(urllib.error.HTTPError):
                urllib.request.urlopen(server.url.replace("cb323.bin", "../ggs_direct.py"))


class FakeController:
    """Behaves like the real one: decrypts, answers, fetches the file, restarts."""

    name, pcode, hardware = "SF-GGS-CB", 1004, "2.4"

    def __init__(self, version="3.23", fetches=True, refuses=False, breaks=0, forgets=0):
        self.version, self.fetches, self.refuses, self.breaks = version, fetches, refuses, breaks
        self.forgets, self.busy = forgets, 0
        self.address, self.booted, self.installed, self.commands = "AA:BB", time.monotonic() - 1000, None, []

    busy_after_break = 0

    def answer(self, message):
        self.commands.append(message["method"])
        reply = {"method": message["method"], "msgId": message["msgId"], "pid": "P1", "code": 200, "msg": "ok"}
        if message["method"] == "getSysSta":
            reply["data"] = {"sys": {"ver": self.version, "hwver": self.hardware, "upTime": int(time.monotonic() - self.booted)}}
        elif message["method"] == "ota":
            if self.refuses:
                return {**reply, "code": 500, "msg": "busy"}
            if self.busy:
                self.busy -= 1
            elif self.fetches:
                threading.Thread(target=self.fetch, args=(message["params"],), daemon=True).start()
        return reply

    def fetch(self, order):
        if self.breaks:
            self.breaks -= 1
            self.busy = self.busy_after_break
            address = order["url"].split("/")[2].split(":")
            with socket.create_connection((address[0], int(address[1]))) as raw:
                raw.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("hh" if os.name == "nt" else "ii", 1, 0))
                raw.sendall(b"GET /cb323.bin HTTP/1.0\r\n\r\n")
                raw.recv(20000)
            return
        image = urllib.request.urlopen(order["url"]).read()
        if self.forgets:  # gives up although everything was sent
            self.forgets -= 1
            return
        if len(image) == order["len"] and hashlib.md5(image).hexdigest().upper() == order["md5"]:
            self.installed, self.booted = image, time.monotonic()


class FakePlug(FakeController):
    name, pcode, hardware = "SF-GGS-PS1", 1007, "EU-240-V1.5"

    def __init__(self, version="1.13", **options):
        super().__init__(version, **options)


def fake_bleak(*devices):
    class Client:
        def __init__(self, device):
            self.device, self.frames = device, Reassembler(device.pcode)

        async def connect(self): pass
        async def disconnect(self): pass

        async def start_notify(self, _uuid, callback):
            self.callback = callback

        async def write_gatt_char(self, _uuid, data, response):
            for _version, text in self.frames.feed(data):
                for frame in build_frames(self.device.answer(json.loads(text)), 150, 2, self.device.pcode):
                    self.callback(None, bytearray(frame))

    class Scanner:
        @staticmethod
        async def discover(timeout, return_adv):
            time.sleep(0.05)
            return {d.address: (d, types.SimpleNamespace(local_name=d.name, rssi=-50))
                    for d in devices}

    return mock.patch.dict(sys.modules, {"bleak": types.SimpleNamespace(BleakClient=Client, BleakScanner=Scanner)})


class Install(unittest.TestCase):
    image = os.urandom(100000)

    def install(self, *devices, answers=("yes",), **options):
        real_sleep = asyncio.sleep
        with fake_bleak(*devices), mock.patch("builtins.input", side_effect=list(answers)), \
                mock.patch.object(tool.asyncio, "sleep", lambda s: real_sleep(min(s, 0.02))):
            return quiet(asyncio.run, tool.install(self.image, "test", "127.0.0.1", options.get("wanted"),
                                                   options.get("any_version", False),
                                                   options.get("product", tool.CONTROLLER)))[1]

    def test_complete_run(self):
        device = FakeController()
        output = self.install(device)
        self.assertEqual(device.installed, self.image)
        self.assertIn("restarted with the new firmware", output)

    def test_restart_is_only_reported_after_a_restart(self):
        for uptime_now, expected in ((1000, False), (3, True)):  # seconds, before it was 1000
            device = FakeController()
            device.booted = time.monotonic() - uptime_now
            real_sleep = asyncio.sleep
            with fake_bleak(device), mock.patch.object(tool.asyncio, "sleep", lambda s: real_sleep(min(s, 0.02))):
                seen = asyncio.run(tool.restarted(device.address, tool.CONTROLLER, 1000, time.monotonic(), 5))
            self.assertIs(seen, expected)

    def test_anything_but_yes_sends_nothing(self):
        for answer in ("", "y", "no"):
            device = FakeController()
            with self.assertRaises(tool.ToolError):
                self.install(device, answers=(answer,))
            self.assertNotIn("ota", device.commands)

    def test_other_version_is_stopped_before_asking(self):
        device = FakeController(version="3.30")
        with self.assertRaisesRegex(tool.ToolError, "3.30"):
            self.install(device, answers=())
        self.assertNotIn("ota", device.commands)

    def test_refusal_is_reported(self):
        with self.assertRaisesRegex(tool.ToolError, "busy"):
            self.install(FakeController(refuses=True))

    def test_file_never_fetched(self):
        with mock.patch.object(tool, "FIRST_WAIT", 0.2):
            with self.assertRaisesRegex(tool.ToolError, "firewall"):
                self.install(FakeController(fetches=False))

    def test_broken_transfer_is_repeated(self):
        device = FakeController(breaks=2)
        with mock.patch.object(self, "image", os.urandom(6_000_000)):
            output = self.install(device)
            self.assertEqual(device.installed, self.image)
        self.assertIn("trying again (3 of 6)", output)

    def test_new_transfer_ignored_while_the_old_one_ends(self):
        device = FakeController(breaks=1)
        device.busy_after_break = 1
        with mock.patch.object(self, "image", os.urandom(6_000_000)), \
                mock.patch.object(tool, "NEXT_WAIT", 0.3):
            self.install(device)
            self.assertEqual((device.commands.count("ota"), device.installed), (3, self.image))

    def test_everything_sent_but_not_installed_is_no_success(self):
        device = FakeController(forgets=1)
        output = self.install(device)
        self.assertEqual((device.commands.count("ota"), device.installed), (2, self.image))
        self.assertIn("trying again (2 of 6)", output)
        with self.assertRaisesRegex(tool.ToolError, "keeps its current firmware"):
            self.install(FakeController(forgets=99))

    def test_gives_up_after_the_last_attempt(self):
        device = FakeController(breaks=99)
        with mock.patch.object(self, "image", os.urandom(6_000_000)):
            with self.assertRaisesRegex(tool.ToolError, "keeps its current firmware"):
                self.install(device)
        self.assertEqual((device.commands.count("ota"), device.installed), (tool.ATTEMPTS, None))

    def test_two_controllers_need_a_choice(self):
        first, second = FakeController(), FakeController()
        second.address = "CC:DD"
        self.install(first, second, answers=("2", "yes"))
        self.assertEqual((first.commands, second.installed), ([], self.image))
        with self.assertRaises(tool.ToolError):
            self.install(first, second, answers=("",))
        self.assertEqual(first.commands, [])

    def test_plug_complete_run(self):
        plug, controller = FakePlug(), FakeController()
        controller.address = "CC:DD"
        output = self.install(controller, plug, product=tool.PLUG)  # no question which one, only plugs count
        self.assertEqual((plug.installed, controller.commands), (self.image, []))
        self.assertIn("Unplug whatever is connected", output)
        self.assertIn("the plug restarted with the new firmware", output)

    def test_a_plug_never_gets_the_controller_firmware(self):
        plug = FakePlug()
        with self.assertRaisesRegex(tool.ToolError, "No controller found"):
            self.install(plug, answers=())
        self.assertEqual(plug.commands, [])

    def test_plug_with_unknown_hardware_or_version_is_stopped(self):
        for change, message in (({"hardware": "S-ZC5"}, "S-ZC5"), ({"version": "1.12"}, "1.12")):
            plug = FakePlug()
            vars(plug).update(change)
            with self.assertRaisesRegex(tool.ToolError, message):
                self.install(plug, answers=(), product=tool.PLUG)
            self.assertNotIn("ota", plug.commands)

    def test_names(self):
        for name, product in (("SF-GGS-CB", tool.CONTROLLER), ("SF-GGS-PS1", tool.PLUG), ("SF-GGS-PS1-1A2B", tool.PLUG),
                              ("SF-GGS-PS10", None), ("SF-GGS-PS5", None), ("", None)):
            self.assertIs(tool.product_of(name), product, name)

    def test_check_shows_a_plug(self):
        for version, expected in (("1.13", "Add --plug"), ("1.9", "update it with the phone app")):
            with fake_bleak(FakePlug(version)):
                self.assertIn(expected, quiet(tool.main, ["check"])[1])

    def test_other_devices_are_ignored(self):
        other = FakeController()
        other.name = "Headphones"
        with self.assertRaisesRegex(tool.ToolError, "No controller found"):
            self.install(other, answers=())


class CommandLine(unittest.TestCase):
    def test_install_needs_home_assistant(self):
        with mock.patch.object(tool, "load_official", return_value=b"x"), \
                mock.patch.object(tool, "patch", return_value=b"y"), \
                mock.patch.object(tool, "check_home_assistant", return_value="Nothing answers"), \
                mock.patch.object(tool, "install") as install:
            code, output = quiet(tool.main, ["install", "--ha", "192.168.1.10"])
        self.assertEqual(code, 1)
        self.assertIn("Nothing answers", output)
        install.assert_not_called()

    def test_no_download_without_consent(self):
        with mock.patch.object(tool.Path, "exists", return_value=False), \
                mock.patch.object(tool.urllib.request, "urlopen") as urlopen:
            with self.assertRaises(tool.ToolError):
                quiet(tool.load_official, None, lambda _question: False)
        urlopen.assert_not_called()


if __name__ == "__main__":
    unittest.main()

# /// script
# requires-python = ">=3.10"
# dependencies = ["bleak>=0.22"]
# ///
"""Connect Spider Farmer GGS devices straight to Home Assistant: controllers, power strips, the plug and SE lights.

    uv run ggs_direct.py install     patch the official firmware and install it over Bluetooth
    uv run ggs_direct.py check       show the devices in range, changes nothing
    uv run ggs_direct.py build       only write the patched file, to inspect or compare it
    uv run ggs_direct.py restore     put the unmodified official firmware back

The tool recognises the device over Bluetooth and takes the firmware that belongs to it.
The patch is made on your computer from the manufacturer's own file. See README.md.
"""
from __future__ import annotations

import argparse
import asyncio
import functools
import hashlib
import http.server
import ipaddress
import json
import operator
import re
import socket
import ssl
import struct
import sys
import threading
import time
import urllib.request
from dataclasses import dataclass
from pathlib import Path

from ggs_ble.protocol import NOTIFY_UUID, WRITE_UUID, Reassembler, build_frames


# Source paths the firmware only prints in an internal error message. Their space holds CERT_NAME.
SPARE_S3 = b"D:/Project/GGS/ESP-COMMON/components/common_cmd_console/cmd_ethernet.c\0"
SPARE_P4 = b"/builds/idf/crosstool-NG/.build/riscv32-esp-elf/src/newlib/newlib/libc/stdlib/gdtoa-gethex.c\0"
SOCKETS = "Unplug whatever is connected to it. The sockets may switch during the restart."


@dataclass(frozen=True)
class Product:
    """What differs between the devices. Everything else in their firmware that matters here is the same code."""

    key: str             # for --model
    noun: str            # in messages
    model: str           # start of the Bluetooth name
    pcode: int           # selects the key of the Bluetooth messages
    version: str
    size: int
    sha256: str
    mqtt_config: int     # esp_mqtt_client_config_t in RAM, its initial values are part of the image
    file: str
    hardware: tuple[str, ...] = ()  # the image is made for these, empty if that is not known
    tested: str = ""     # on which real device
    before: str = ""     # what to know before installing
    spare: bytes = SPARE_S3

    @property
    def url(self) -> str:
        return "http://mz-iot.oss-accelerate.aliyuncs.com/SF-FIRMWARE/" + self.file

    @property
    def path(self) -> str:
        """Under which the device fetches the file."""
        return f"/{self.model.rpartition('-')[2]}{self.version.replace('.', '')}.bin".lower()


CONTROLLER = Product(
    key="controller", noun="controller", model="SF-GGS-CB", pcode=1004, version="3.23", size=2222240,
    sha256="85debac6096bf406fb27b3b898955b5b2a38fad448f3125257f80e09246fce31",
    mqtt_config=0x3FCAB120, file="SF-GGS-CB-3.23-0-2-1.bin", tested="one controller with hardware 2.4")
PLUG = Product(
    key="plug", noun="S-Station plug", model="SF-GGS-PS1", pcode=1007, version="1.13", size=1844320,
    sha256="fd8599fefdb9e517a2145a976042a5345ce1ac1326413da53df290aa13157b48",
    mqtt_config=0x3FC9CA70, file="SF-GGS-PS1-1.13-0-1-2.bin", hardware=("EU-240", "US-240", "US-110"),
    tested="one plug", before=SOCKETS)
AC5 = Product(
    key="ac5", noun="AC5 power strip", model="SF-GGS-PS5", pcode=1002, version="3.23", size=1662464,
    sha256="4bad5b08d2ffcda9992863d488f0e4a79350997c421ba56eeeba6e7b92df1f30",
    mqtt_config=0x3FCA1118, file="SF-GGS-PS5-3.23-0-1-2.bin", hardware=("S-ZC5",), before=SOCKETS)
AC10 = Product(
    key="ac10", noun="AC10 power strip", model="SF-GGS-PS10", pcode=1003, version="3.23", size=1662720,
    sha256="99a3c197c720544b0169b80b8a78dd811113d900c0614fc8d6d36ab4fdda3ad5",
    mqtt_config=0x3FCA1118, file="SF-GGS-PS10-3.23-0-1-2.bin", hardware=("S-ZC10",), before=SOCKETS)
LIGHT = Product(
    key="light", noun="SE light", model="SF-GGS-LC", pcode=1005, version="1.7", size=1609296,
    sha256="51b5b10068cb845fe96c708b3c811a83ed3b4ff9b2369769733061b1885d85fa",
    mqtt_config=0x3FCA1420, file="SF-GGS-LC-1.7-0-1-2.bin", hardware=("S-TG-A",),
    before="The light may go off or change its brightness during the restart.")
PRO_BEFORE = "The Home Assistant integration does not support the Pro yet: it connects, but no entities appear."
# Two hardware generations with the same Bluetooth name. The first digit of the version tells them apart, and each
# refuses the firmware of the other because the project name in the file differs.
PRO = Product(
    key="pro", noun="Pro controller", model="SF-GGS-ICB", pcode=1008, version="2.22", size=5023616,
    sha256="c33f724d946a165ae9bf2431cf64a4cc17750361a7004c189bbd6c73370042be",
    mqtt_config=0x4FF187B0, file="SF-GGS-ICB-2.22.bin", before=PRO_BEFORE, spare=SPARE_P4)
PRO_V3 = Product(
    key="pro-v3", noun="Pro controller", model="SF-GGS-ICB", pcode=1008, version="3.3", size=5098416,
    sha256="929772a23bdb82dae30ca7a2fb946fe74889047a99d475cb45e1c0999d36fab7",
    mqtt_config=0x4FF5A2D0, file="SF-GGS-ICB-3.3.bin", before=PRO_BEFORE, spare=SPARE_P4)
PRODUCTS = (CONTROLLER, PLUG, AC5, AC10, LIGHT, PRO, PRO_V3)

DEFAULT_HOST = "homeassistant.local"
ATTEMPTS = 6
FIRST_WAIT, NEXT_WAIT = 45.0, 10.0  # seconds until the device must ask for the file
WEB_PORT = 8123  # Home Assistant's web page, not the integration

DEFAULT_URI = b"mqtts://sf.mqtt.spider-farmer.com\0"
CERT_NAME = b"sf.mqtt.spider-farmer.com\0"


class ToolError(Exception):
    """A problem the user can read and act on."""


# --------------------------------------------------------------------------- firmware


def check_address(address: str, port: int) -> None:
    """Allow what the device can reach: an IPv4 address or a .local name in its own network."""
    if not re.fullmatch(r"[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?\.local", address):
        try:
            ip = ipaddress.IPv4Address(address)
        except ValueError:
            raise ToolError(f"'{address}' is neither an IPv4 address nor a .local name.") from None
        if ip.is_loopback or ip.is_unspecified or ip.is_multicast:
            raise ToolError(f"{address} cannot be reached by the device.")
    if not 0 < port < 65536:
        raise ToolError(f"{port} is not a valid port.")
    if port == WEB_PORT:
        raise ToolError(f"Port {WEB_PORT} is the web page of Home Assistant. The integration uses 8000, leave out --port.")
    if len(server_uri(address, port)) > len(DEFAULT_URI):
        raise ToolError(f"The name {address} is too long for the firmware. Use the IP address.")


def server_uri(address: str, port: int) -> bytes:
    return f"mqtts://{address}:{port}".encode() + b"\0"


def read_address(text: str, port: int) -> str:
    """Accept what people have at hand, also http://homeassistant.local:8123 from the browser."""
    host, _, typed = text.strip().lower().split("://")[-1].split("/")[0].partition(":")
    host = host or DEFAULT_HOST
    if typed and typed != str(port):
        print(f"Port {typed} is ignored, the device uses port {port} of the integration.")
    try:
        ipaddress.IPv4Address(host)
    except ValueError:
        try:
            address = socket.gethostbyname(host)
        except (OSError, UnicodeError):
            raise ToolError(f"'{host}' was not found. Use the IP address, for example 192.168.1.10.") from None
        if not host.endswith(".local"):
            print(f"{host} is {address}. This address is written into the firmware, so it must not change.")
            host = address
    check_address(host, port)
    return host


def check_official(image: bytes, product: Product) -> None:
    if hashlib.sha256(image).hexdigest() != product.sha256:
        raise ToolError(f"This is not the official {product.model} {product.version} file, so it is not used.")


def patch(image: bytes, address: str, port: int = 8000, product: Product = CONTROLLER) -> bytes:
    """Return the official image with a new default server. Same input, same output, always.

    1. The default server address becomes mqtts://<address>:<port>.
    2. The TLS check compares the certificate with its fixed name instead of the address, so the
       certificate is still verified.
    """
    check_official(image, product)
    check_address(address, port)
    data = bytearray(image)
    segments, pos = [], 24
    for _ in range(data[1]):
        load, size = struct.unpack_from("<II", data, pos)
        segments.append((load, pos + 8, size))
        pos += 8 + size

    def to_file(memory: int) -> int:
        return next(f + memory - a for a, f, n in segments if a <= memory < a + n)

    def to_memory(offset: int) -> int:
        return next(a + offset - f for a, f, n in segments if f <= offset < f + n)

    def only(text: bytes) -> int:
        if data.count(text) != 1:
            raise ToolError("Unexpected firmware layout.")
        return data.index(text)

    uri = server_uri(address, port)
    uri_at, spare_at, config = only(DEFAULT_URI), only(product.spare), to_file(product.mqtt_config)
    words = struct.unpack_from("<17I", data, config)
    if words[4] != 8883 or words[10] or words[12]:
        raise ToolError("Unexpected MQTT configuration.")

    data[uri_at:uri_at + len(DEFAULT_URI)] = uri.ljust(len(DEFAULT_URI), b"\0")
    data[spare_at:spare_at + len(CERT_NAME)] = CERT_NAME
    struct.pack_into("<I", data, config + 48, to_memory(spare_at))  # verification.common_name

    checksum = 0xEF
    for _, offset, size in segments:
        checksum = functools.reduce(operator.xor, data[offset:offset + size], checksum)
    end = (pos + 16) & ~15
    if data[23] != 1 or len(data) != end + 32:
        raise ToolError("Unexpected image size.")
    data[end - 1] = checksum
    data[end:] = hashlib.sha256(data[:end]).digest()
    return bytes(data)


def changes(old: bytes, new: bytes) -> list[tuple[int, int]]:
    """Changed areas as (offset, length). Gaps of up to 4 equal bytes are joined."""
    areas: list[list[int]] = []
    for at in (i for i, (a, b) in enumerate(zip(old, new)) if a != b):
        if areas and at - areas[-1][1] <= 5:
            areas[-1][1] = at
        else:
            areas.append([at, at])
    return [(a, b - a + 1) for a, b in areas]


def load_official(path: str | None, ask, product: Product = CONTROLLER) -> bytes:
    file = Path(path) if path else Path(__file__).with_name(product.file)
    if not file.exists():
        if path:
            raise ToolError(f"File not found: {file}")
        print(f"The official firmware {product.version} is needed ({product.size / 2**20:.1f} MB, from the manufacturer's "
              f"server):\n  {product.url}")
        if not ask("Download it now?"):
            raise ToolError("Stopped. You can also pass the file with --firmware.")
        try:
            with urllib.request.urlopen(product.url, timeout=30) as reply:
                image = reply.read(product.size + 1)
        except OSError as error:
            raise ToolError(f"Download failed: {error}") from None
        check_official(image, product)
        file.write_bytes(image)
        return image
    image = file.read_bytes()
    check_official(image, product)
    return image


# --------------------------------------------------------------------------- network


def check_home_assistant(address: str, port: int) -> str | None:
    """Return a problem as text, or None if the integration answers with the expected certificate."""
    context = ssl.create_default_context()
    context.check_hostname = False
    context.verify_mode = ssl.CERT_NONE  # the device verifies it, here only the name is looked at
    try:
        with socket.create_connection((address, port), timeout=5) as raw, context.wrap_socket(raw) as tls:
            certificate = tls.getpeercert(binary_form=True) or b""
    except (ssl.SSLError, ConnectionResetError):
        return f"Something answers at {address}:{port}, but it is not the integration."
    except OSError:
        return f"Nothing answers at {address}:{port}."
    if CERT_NAME[:-1] not in certificate:
        return f"{address}:{port} uses a certificate the device will not accept."
    return None


def local_ip(target: str) -> str:
    """The address of this computer in the network that leads to target. Sends nothing."""
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
        try:
            probe.connect((target, 9))
        except OSError:
            raise ToolError("This computer has no network connection.") from None
        return probe.getsockname()[0]


class FileServer:
    """Offers one file on the local network while the device fetches it."""

    def __init__(self, content: bytes, host: str, path: str = CONTROLLER.path) -> None:
        self.sent = 0
        self.done = threading.Event()
        self.broken = threading.Event()
        server = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def reply(self, body: bool) -> None:
                if self.path != path:
                    self.send_error(404)
                    return
                first, last, partial = 0, len(content) - 1, False
                wanted = self.headers.get("Range", "")
                if wanted.startswith("bytes="):
                    a, _, b = wanted[6:].partition("-")
                    if a.isdigit() and int(a) <= last and (not b or b.isdigit()):
                        first, last, partial = int(a), min(int(b or last), last), True
                self.send_response(206 if partial else 200)
                self.send_header("Content-Type", "application/octet-stream")
                self.send_header("Content-Length", str(last - first + 1))
                if partial:
                    self.send_header("Content-Range", f"bytes {first}-{last}/{len(content)}")
                self.end_headers()
                if body:
                    for at in range(first, last + 1, 16384):
                        part = content[at:min(at + 16384, last + 1)]
                        self.wfile.write(part)
                        server.sent = max(server.sent, at + len(part))
                    if server.sent == len(content):
                        server.done.set()

            def do_GET(self) -> None:
                try:
                    self.reply(True)
                except OSError:
                    server.broken.set()  # the device closed the connection

            def do_HEAD(self) -> None:
                self.reply(False)

            def log_message(self, *_args) -> None:
                pass

        self.http = http.server.ThreadingHTTPServer((host, 0), Handler)
        self.url = f"http://{host}:{self.http.server_address[1]}{path}"

    def __enter__(self) -> "FileServer":
        threading.Thread(target=self.http.serve_forever, daemon=True).start()
        return self

    def __exit__(self, *_exc) -> None:
        self.http.shutdown()
        self.http.server_close()


# --------------------------------------------------------------------------- Bluetooth


def products_of(name: str) -> tuple[Product, ...]:
    """The products with this Bluetooth name. A digit after the model means another one: PS10 is not a PS1."""
    return tuple(p for p in PRODUCTS if name.startswith(p.model) and not name[len(p.model):][:1].isdigit())


async def scan(seconds: float = 8.0) -> list[tuple]:
    """Known devices in range as (device, name, signal), strongest first."""
    from bleak import BleakScanner

    found = await BleakScanner.discover(timeout=seconds, return_adv=True)
    named = [(device, adv.local_name or device.name or "", adv.rssi) for device, adv in found.values()]
    return sorted((x for x in named if products_of(x[1])), key=lambda x: -x[2])


class Connection:
    """One Bluetooth connection. Messages use the format of the manufacturer's app."""

    def __init__(self, device, product: Product) -> None:
        from bleak import BleakClient

        self.ble, self.product = BleakClient(device), product
        self.frames = Reassembler(product.pcode)
        self.waiting: dict[str, asyncio.Future] = {}
        self.pid = ""

    async def __aenter__(self) -> "Connection":
        await self.ble.connect()
        await self.ble.start_notify(NOTIFY_UUID, self.received)
        return self

    async def __aexit__(self, *_exc) -> None:
        try:
            await self.ble.disconnect()
        except Exception:  # noqa: BLE001 - it may already be restarting
            pass

    def received(self, _characteristic, data: bytearray) -> None:
        for _version, text in self.frames.feed(bytes(data)):
            try:
                message = json.loads(text or "")
            except ValueError:
                continue
            if not isinstance(message, dict):
                continue
            self.pid = message.get("pid") or self.pid
            future = self.waiting.pop(str(message.get("msgId", "")), None)
            if future and not future.done():
                future.set_result(message)

    async def request(self, method: str, params: dict | None = None, timeout: float = 12.0) -> dict:
        number = str(int(time.time() * 1000))
        message = {"method": method, "pid": self.pid, "msgId": number}
        if params is not None:
            message["params"] = params
        future = self.waiting[number] = asyncio.get_running_loop().create_future()
        for frame in build_frames(message, 150, 2, self.product.pcode):
            await self.ble.write_gatt_char(WRITE_UUID, frame, response=True)
        try:
            answer = await asyncio.wait_for(future, timeout)
        except asyncio.TimeoutError:
            raise ToolError(f"The {self.product.noun} did not answer. Close the phone app and try again. "
                            "If its firmware is old, update it with the app first.") from None
        if answer.get("code") != 200:
            raise ToolError(f"The {self.product.noun} refused '{method}': {answer.get('code')} {answer.get('msg', '')}")
        return answer

    async def status(self) -> dict:
        return ((await self.request("getSysSta")).get("data") or {}).get("sys") or {}


@dataclass
class Target:
    """A device that was chosen and has told its version."""

    device: object
    name: str
    product: Product
    status: dict
    read_at: float


async def find(wanted: str | None, model: Product | None) -> list[tuple]:
    print("Looking for devices over Bluetooth ...")
    found = [x for x in await scan() if (not wanted or x[0].address.upper() == wanted.upper())
             and (not model or products_of(x[1])[0].model == model.model)]
    if not found:
        raise ToolError(f"No {model.noun if model else 'device'} found. Move closer and close the phone app, only one "
                        "connection is possible.")
    return found


async def look_at(device, name: str) -> Target:
    async with Connection(device, products_of(name)[0]) as connection:
        status, read_at = await connection.status(), time.monotonic()
    print(f"  firmware {status.get('ver', '?')}, hardware {status.get('hwver', '?')}")
    return Target(device, name, product_for(name, status), status, read_at)


async def choose(wanted: str | None = None, model: Product | None = None) -> Target:
    found, number = await find(wanted, model), "1"
    for line, (device, name, signal) in enumerate(found, 1):
        print(f"  {line}. {products_of(name)[0].noun}  {name}  {device.address}  signal {signal} dBm")
    if len(found) > 1:
        number = input("More than one device is in range. Number of YOUR device: ").strip()
        if not number.isdigit() or not 1 <= int(number) <= len(found):
            raise ToolError("Stopped, no device chosen.")
    return await look_at(*found[int(number) - 1][:2])


async def check(wanted: str | None = None, model: Product | None = None) -> None:
    for device, name, signal in await find(wanted, model):
        print(f"\n{products_of(name)[0].noun}  {name}  {device.address}  signal {signal} dBm")
        try:
            target = await look_at(device, name)
        except Exception as error:  # noqa: BLE001 - it may belong to a neighbour, go on with the next one
            print(f"  not readable: {error or type(error).__name__}")
            continue
        problem = hardware_problem(target.status, target.product) or version_problem(target.status, target.product)
        print(f"  {problem or 'Ready for this tool.'}")


def major(version: object) -> str:
    return str(version).lstrip("vV").partition(".")[0]


def product_for(name: str, status: dict) -> Product:
    """Only the Pro has two: same name, but the first digit of the version differs."""
    candidates = products_of(name)
    return next((p for p in candidates if major(p.version) == major(status.get("ver", ""))), candidates[0])


def hardware_problem(status: dict, product: Product) -> str | None:
    hardware = str(status.get("hwver", "unknown"))
    if not product.hardware or hardware.startswith(product.hardware):
        return None
    return (f"The {product.noun} reports hardware {hardware}, but the firmware is made for "
            f"{', '.join(product.hardware)}.")


def version_problem(status: dict, product: Product) -> str | None:
    if str(status.get("ver", "")) == product.version:
        return None
    return (f"The {product.noun} runs {status.get('ver', 'an unknown version')}, this tool is made for "
            f"{product.version}. If yours is older, update it with the phone app first.")


def refuse_wrong_device(target: Target, any_version: bool) -> None:
    status, product = target.status, target.product
    # Of the two Pros, the version also tells which one it is. There it can only be ignored after the first digit.
    known = len(products_of(target.name)) == 1 or major(status.get("ver", "")) == major(product.version)
    ignore = any_version and known
    problem = hardware_problem(status, product) or (None if ignore else version_problem(status, product))
    if problem:
        raise ToolError(problem)


async def send(device, image: bytes, host: str, product: Product, first_wait: float, stall: float = 30.0) -> bool | None:
    """Let the device fetch the image once. None if it never asked for it.

    True means that everything was sent, which is not yet a success.
    """
    with FileServer(image, host, product.path) as server:
        async with Connection(device, product) as controller:
            await controller.status()  # fills in the product id
            await controller.request("ota", {"ver": product.version, "len": len(image), "url": server.url,
                                             "md5": hashlib.md5(image).hexdigest().upper()})
        # Bluetooth is closed during the transfer, which leaves the device more memory and radio time.
        last, since = 0, time.monotonic()
        while not server.done.is_set():
            await asyncio.sleep(0.5)
            if server.sent > last:
                last, since = server.sent, time.monotonic()
                print(f"\r  {100 * last // len(image):3d} %", end="", flush=True)
            elif server.broken.is_set() or time.monotonic() - since > (stall if last else first_wait):
                break
        print()
        if server.done.is_set():
            await asyncio.sleep(2)  # let the last bytes leave this computer
            return True
        if not last and not server.broken.is_set():
            return None
        return False


async def restarted(address: str, product: Product, uptime: int, read_at: float, seconds: float = 90.0) -> bool | None:
    """True after a restart, False if the device simply kept running, None if it does not answer."""
    end, running = time.monotonic() + seconds, 0
    await asyncio.sleep(5)  # it checks the file before it restarts
    while time.monotonic() < end:
        await asyncio.sleep(3)
        try:
            for device, _name, _signal in await scan(5):
                if device.address == address:
                    async with Connection(device, product) as controller:
                        status = await controller.status()
                    expected = uptime + time.monotonic() - read_at
                    if int(status.get("upTime", expected)) < expected - 10:
                        return True
                    running += 1
        except Exception:  # noqa: BLE001 - it is still starting
            continue
        if running >= 2:
            return False
    return None


# --------------------------------------------------------------------------- commands


def ask_yes(question: str) -> bool:
    return input(f"{question} Type yes: ").strip().lower() == "yes"


async def install(image: bytes, what: str, host: str, target: Target) -> None:
    device, product, status = target.device, target.product, target.status
    print(f"\nReady to install {what}\n  on {product.noun} {target.name}  {device.address}")
    print(f"  Tested on {product.tested} so far." if product.tested else
          f"  NOT TESTED on a real {product.noun} yet. Only the firmware files were compared, you would be the first.")
    if product.before:
        print(f"  {product.before}")
    if not ask_yes("Install it now?"):
        raise ToolError("Stopped, nothing was changed.")
    print(f"Keep the {product.noun} powered on.")
    for attempt in range(1, ATTEMPTS + 1):
        if attempt > 1:
            print(f"The transfer broke off, trying again ({attempt} of {ATTEMPTS}) ...")
        sent = await send(device, image, host, product, FIRST_WAIT if attempt == 1 else NEXT_WAIT)
        if sent is None and attempt == 1:
            raise ToolError(f"The {product.noun} never fetched the file from {host}. It keeps its current firmware.\n"
                            "Allow Python in the firewall and put this computer in the same network.")
        if not sent:
            # While it cannot log in to its server, the firmware restarts its WiFi about once a minute, and the
            # transfer takes most of that time. A broken transfer means it just happened, so go again right away.
            await asyncio.sleep(2)
            continue
        print("Waiting for the restart ...")
        result = await restarted(device.address, product, int(status.get("upTime", 0)), target.read_at)
        if result:
            print(f"Done, the {product.noun} restarted with the new firmware.")
            return
        if result is None:
            raise ToolError(f"The {product.noun} does not answer over Bluetooth. Look whether it is running, "
                            "then run 'check'.")
    raise ToolError(f"The transfer broke off every time. The {product.noun} keeps its current firmware.\n"
                    "While it cannot log in to its current server, it restarts its WiFi about every 40 seconds.\n"
                    "If you block the manufacturer's cloud, allow it during the installation. See README.md.")


def patched(args: argparse.Namespace, product: Product, address: str) -> bytes:
    official = load_official(args.firmware, ask_yes, product)
    image = patch(official, address, args.port, product)
    different = sum(a != b for a, b in zip(official, image))
    print(f"Patched for {address}:{args.port}, {different} of {len(image)} bytes differ:")
    for offset, length in changes(official, image):
        print(f"  0x{offset:06x}  {length} bytes")
    print(f"  SHA-256 {hashlib.sha256(image).hexdigest()}")
    return image


def arguments(argv: list[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("command", choices=("install", "check", "build", "restore"))
    parser.add_argument("--ha", metavar="ADDRESS",
                        help=f"Home Assistant, a .local name or IP address (usually {DEFAULT_HOST})")
    parser.add_argument("--port", type=int, default=8000, help="port of the integration (default 8000)")
    parser.add_argument("--firmware", metavar="FILE", help="official firmware file, if you already have it")
    parser.add_argument("--model", choices=[p.key for p in PRODUCTS],
                        help="for 'build', otherwise the controller. The other commands recognise the device")
    parser.add_argument("--plug", dest="model", action="store_const", const=PLUG.key, help=argparse.SUPPRESS)
    parser.add_argument("--output", metavar="FILE", default="ggs-direct.bin", help="target file of 'build'")
    parser.add_argument("--controller", "--bluetooth", metavar="ADDRESS",
                        help="Bluetooth address, if several are in range")
    parser.add_argument("--host-ip", metavar="IP", help="address of this computer, if it is detected wrongly")
    parser.add_argument("--any-version", action="store_true", help="allow a device that runs another version")
    return parser.parse_args(argv)


async def run(args: argparse.Namespace) -> None:
    # One event loop for everything, because Bluetooth devices belong to the loop that found them.
    model = next((p for p in PRODUCTS if p.key == args.model), None)
    if args.command == "build":
        address = read_address(args.ha or input(f"Address of Home Assistant (Enter for {DEFAULT_HOST}): "), args.port)
        image = patched(args, model or CONTROLLER, address)
        Path(args.output).write_bytes(image)
        print(f"Written: {args.output}")
        return

    if args.command == "check":
        await check(args.controller, model)
        return

    target = await choose(args.controller, model)
    product = target.product
    refuse_wrong_device(target, args.any_version)

    if args.command == "restore":
        image = load_official(args.firmware, ask_yes, product)
        print("This puts the unmodified firmware back. The device then talks to the manufacturer's cloud again.")
        await install(image, f"the official firmware {product.version}", args.host_ip or local_ip("192.0.2.1"), target)
        return

    address = read_address(args.ha or input(f"Address of Home Assistant (Enter for {DEFAULT_HOST}): "), args.port)
    image = patched(args, product, address)
    problem = check_home_assistant(address, args.port)
    if problem:
        raise ToolError(f"{problem}\nInstall and set up the Home Assistant integration first.")
    print("Home Assistant answers with the right certificate.")
    await install(image, f"firmware {product.version} for Home Assistant at {address}:{args.port}",
                  args.host_ip or local_ip(address), target)
    print(f"Now look in Home Assistant, the {product.noun} should appear there within a minute.")


def main(argv: list[str] | None = None) -> int:
    args = arguments(argv)
    try:
        asyncio.run(run(args))
    except ToolError as error:
        print(f"\n{error}", file=sys.stderr)
        return 1
    except (KeyboardInterrupt, EOFError):
        print("\nStopped.", file=sys.stderr)
        return 1
    except Exception as error:  # noqa: BLE001
        if type(error).__module__.startswith("bleak"):
            print(f"\nBluetooth problem: {error}\nIs Bluetooth switched on and the phone app closed?", file=sys.stderr)
            return 1
        raise
    return 0


if __name__ == "__main__":
    sys.exit(main())

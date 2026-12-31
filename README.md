# GGS Direct

Connects **Spider Farmer GGS devices** straight to Home Assistant, without a man-in-the-middle proxy, DNS tricks or
opening the case.

| Device | Bluetooth name | Firmware | Tried on a real device |
|---|---|---|---|
| Controller with display | SF-GGS-CB | **3.23** | Yes, one, `install` and `restore` |
| S-Station, the single plug | SF-GGS-PS1 | **1.13** | Yes, one, only `install` |
| AC5 power strip | SF-GGS-PS5 | **3.23** | No |
| AC10 power strip | SF-GGS-PS10 | **3.23** | No |
| SE light (SE4500 and others with the SF-GGS-LC dimmer) | SF-GGS-LC | **1.7** | No |
| GGS Pro controller | SF-GGS-ICB | **2.22** or **3.3** | No, and [not usable yet](#other-devices) |

The tool recognises the device over Bluetooth and takes the firmware that belongs to it. This page describes the
controller. For everything else see [Other devices](#other-devices).

The device keeps its original firmware, display and phone app. Only the server it connects to changes: your
Home Assistant instead of the manufacturer's cloud. It works together with the Home Assistant integration from
[cobragt2000/spider_farmer_bridge](https://github.com/cobragt2000/spider_farmer_bridge), which runs unmodified.

> **Unofficial and at your own risk.** Not affiliated with Spider Farmer. Changing the firmware can break the
> device and may void the warranty. So far this was tested on a single controller and a single plug.

## What you need

- A device from the table with exactly that firmware. If yours is older, update it with the phone app first.
- The integration above, installed and set up in Home Assistant, listening on port 8000. Tested with version 4.6.0.
- Home Assistant and the controller in the same network, so the controller finds `homeassistant.local`.
- A computer with Bluetooth near the controller, in the same network, with [uv](https://docs.astral.sh/uv/).
  Only Windows 11 was tested.
- A controller that is **online**, connected to the manufacturer's cloud or to Home Assistant. If you block the cloud in
  your router or with a DNS filter, allow it until the installation is done. See [below](#the-transfer-breaks-off).

## Install

Close the phone app, because the controller accepts only one Bluetooth connection. Then download this repository and run
in its folder:

```
uv run ggs_direct.py check
uv run ggs_direct.py install
```

`check` changes nothing. `install`

1. finds the device, reads its model and version, and stops if the firmware does not belong to it,
2. asks for the address of your Home Assistant, press Enter for `homeassistant.local`,
3. gets the official firmware from the manufacturer's server and patches it on your computer,
4. checks that the integration answers at that address,
5. shows the device and asks before it sends anything,
6. installs over Bluetooth and WiFi and waits for the restart. This takes about 90 seconds.

If your firewall asks, allow Python in private networks. The controller fetches the file from your computer.

**About the address:** You do not need to enter a port. The controller uses port **8000**, where the integration listens.
Port 8123 is only the web page of Home Assistant, and it is ignored if you paste it along. With a `.local` name the
controller finds Home Assistant again when its IP address changes. Use the IP address if the controller is in another
network or VLAN, or if the name is longer than 20 characters. Then give Home Assistant a fixed address in your router,
because it is written into the firmware.

## Afterwards

In the options of the integration:

- **Enable device control** must be on if Home Assistant should switch lights and fans. It is off by default.
- **Block cloud** stops the integration from forwarding data to the manufacturer. It is off by default. The phone app then
  no longer works over the internet. Whether it still works over Bluetooth near the controller was not tested.

In the phone app, **decline firmware updates**. They replace the patch.

## The transfer breaks off

After four failed logins to its server, the firmware restarts its WiFi. That happens about every 40 seconds, and the
transfer takes about 45, so it breaks off each time. The controller keeps its current firmware. Let it reach its server
and run `install` again. The tool repeats a broken transfer on its own, but it cannot win this race.

## Go back

```
uv run ggs_direct.py restore
```

This installs the unmodified official firmware of the same version the same way. The
device then uses the manufacturer's cloud again.

If you ever set a server with `mqtt uri` on the serial console, the controller keeps using that one, whatever is in the
file. Set it back to `mqtts://sf.mqtt.spider-farmer.com` before you use `restore`. The official firmware cannot log in to
Home Assistant, and you would end up in the situation above.

## Other devices

Set the device up in the phone app first, so that it is in your WiFi, and update it there to the version in the table.
Then close the app and run the same commands. If several devices are in range, the tool asks which one you mean.

- **Plug and power strips: unplug whatever is connected.** The sockets may switch during the restart. Never open them while
  they are in a wall socket, their electronics may carry mains voltage.
- **SE light:** it may go off or change its brightness during the restart. Lights without WiFi of their own, which hang on
  a controller, need nothing.
- **GGS Pro:** the integration does not support it yet. It
  [connects, but no entities are created](https://github.com/cobragt2000/spider_farmer_bridge#ggs-pro-testers-wanted), so
  the patch brings you nothing for now. There are two hardware generations, with firmware 2.x and
  3.x. The tool tells them apart by the version, and each refuses the file of the other.
- **Smart G12 is not supported.** Its firmware is a different one, and the integration does not know the device.
- **Sensors, fans, heaters and other accessories** on a cable have no WiFi and need no patch.

**What was checked for the devices nobody has tried:** in the official files, reading the server address, the connection
settings, the update command and the certificates work as on the controller, and the patch changes the same places.
`esptool` finds checksum and hash of every patched file valid. That is not the same as a test on the device. If you
have one and it works, or not, please open an issue.

For `192.168.1.10` you get these files:

| `--model` | SHA-256 of the official file | SHA-256 of the patched file |
|---|---|---|
| `controller` | `85debac6096bf406fb27b3b898955b5b2a38fad448f3125257f80e09246fce31` | `82653b0d7d69c4e6e9afac003b66a6359592ba54dc1b37d7473d423a79d8db5a` |
| `plug` | `fd8599fefdb9e517a2145a976042a5345ce1ac1326413da53df290aa13157b48` | `b01112c62d399705408aae0bd5fcf4ee4f7692fa958fb669f70cd5c39063102f` |
| `ac5` | `4bad5b08d2ffcda9992863d488f0e4a79350997c421ba56eeeba6e7b92df1f30` | `da8da5994b8d368e9bbfa018ed4f951462f6209a1bf0d1bcf2397ceb900245ca` |
| `ac10` | `99a3c197c720544b0169b80b8a78dd811113d900c0614fc8d6d36ab4fdda3ad5` | `537f5e773a5cc5ee7be073e9f8f6e6c193747765583b3fe08144c4056f32b234` |
| `light` | `51b5b10068cb845fe96c708b3c811a83ed3b4ff9b2369769733061b1885d85fa` | `4a910b9b183a547d46fcb1db758e20b258060f6268cf8da3dc9086a81b505d22` |
| `pro` | `c33f724d946a165ae9bf2431cf64a4cc17750361a7004c189bbd6c73370042be` | `12ceabbb5f33c8d262f5c81bead2dfd1284966b6c58e20e4f915de92fe7f7de9` |
| `pro-v3` | `929772a23bdb82dae30ca7a2fb946fe74889047a99d475cb45e1c0999d36fab7` | `63245bef3b9d174c7e5f3a3b1ae7fa697e2171c16e17cbd218ed0514583d2ffd` |
## Do not trust us, check it

No firmware is offered here for download. You build it yourself from the manufacturer's file:

```
uv run ggs_direct.py build --ha homeassistant.local
```

This builds the file for the controller. For another device add `--model`, for example `--model ac10`.

- Any file other than the official one is refused, by its SHA-256.
- The same address always gives the same file. For the controller and `homeassistant.local` its SHA-256 is
  `772566bda3f33de995ee257a2f5b359bc2c4c59e4a59e610a12937b35427e983`.
- The command lists every changed area, 87 bytes in total. There are only these:

| Changed | Why |
|---|---|
| Default server address | Points to your Home Assistant |
| One unused text and one pointer to it | Certificate check uses the name in the certificate, so it stays switched on |
| Checksum and SHA-256 at the end | Required, otherwise the controller refuses the file |

Everything else is still the manufacturer's closed firmware. This tool can show that nothing else was changed, not
what the original does.

## What was tested

All of this on one controller with hardware 2.4 and firmware 3.23, on 29 December 2026. On one S-Station plug with
firmware 1.13 only `install` was tried, on 31 December 2026. It works.

| | |
|---|---|
| `check`, `install` and `restore` over Bluetooth | Works |
| Connection to Home Assistant by IP address and by `homeassistant.local` | Works |
| Address taken only from the file, with no stored address on the controller | Works |
| Settings changed in Home Assistant and in the phone app | Arrive on the controller |

The update goes to the firmware slot that is not running. If the transfer breaks off, the controller keeps running the
firmware it has.

**Do not open the controller for this.** The test unit stopped working later, most likely because pins on its board were
bridged by hand. This tool never needs that.

**Security note:** the controller accepted the update over Bluetooth without pairing or a password. That is how the
original firmware works, and this tool does not change it.

## Tests

```
uv run --with bleak python -m unittest discover -s tests
```

They use simulated devices. The tests that need official firmware run for every file that `install` or `build` has already
downloaded.

## License and credits

MIT, see [LICENSE](LICENSE). The manufacturer's firmware is not part of this repository.

The Bluetooth message format in `ggs_ble/` comes from
[cr0ssn0tice/Spider-Farmer-GGS-Controller-MQTT](https://github.com/cr0ssn0tice/Spider-Farmer-GGS-Controller-MQTT)
(MIT License).

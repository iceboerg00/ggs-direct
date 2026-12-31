# GGS Direct

Connects a **Spider Farmer GGS controller (SF-GGS-CB)** or an **S-Station plug (SF-GGS-PS1)** straight to Home
Assistant, without a man-in-the-middle proxy, DNS tricks or opening the case.

This page describes the controller. The plug works the same way, see [S-Station plug](#s-station-plug) for the differences.

The controller keeps its original firmware, display and phone app. Only the server it connects to changes: your
Home Assistant instead of the manufacturer's cloud. It works together with the Home Assistant integration from
[cobragt2000/spider_farmer_bridge](https://github.com/cobragt2000/spider_farmer_bridge), which runs unmodified.

> **Unofficial and at your own risk.** Not affiliated with Spider Farmer. Changing the firmware can break the
> controller and may void the warranty. So far this was tested on a single controller and a single plug.

## What you need

- SF-GGS-CB with firmware **3.23**. If yours is older, update it with the phone app first.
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

1. asks for the address of your Home Assistant, press Enter for `homeassistant.local`,
2. gets the official firmware from the manufacturer's server and patches it on your computer,
3. checks that the integration answers at that address,
4. shows the controller it found and asks before it sends anything,
5. installs over Bluetooth and WiFi and waits for the restart. This takes about 90 seconds.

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

This installs the unmodified official firmware 3.23 the same way. The controller then uses the manufacturer's cloud again.

If you ever set a server with `mqtt uri` on the serial console, the controller keeps using that one, whatever is in the
file. Set it back to `mqtts://sf.mqtt.spider-farmer.com` before you use `restore`. The official firmware cannot log in to
Home Assistant, and you would end up in the situation above.

## S-Station plug

The single smart plug SF-GGS-PS1 (EU-240, US-240, US-110) with firmware **1.13**. Not for the AC5 and AC10 power strips.

1. **Unplug whatever is connected to the plug.** Its socket may switch during the restart.
2. Set the plug up in the phone app, so that it is in your WiFi, and update it to 1.13 there. Then close the app.
3. Run the same commands with `--plug`:

```
uv run ggs_direct.py check
uv run ggs_direct.py install --plug
```

`uv run ggs_direct.py restore --plug` puts the official firmware back. **Never open the plug while it is in a wall socket,**
its electronics may carry mains voltage.

**Tested on one plug** on 31 December 2026: `install` works. `restore --plug` was not tried. In the firmware files, the code
that reads the server address, starts the connection and installs an update is the same in the plug's 1.13 and the
controller's 3.23, and so are the certificates. The patch changes the same three places. For `192.168.1.10` these are 87 bytes, and the SHA-256 of the result is
`b01112c62d399705408aae0bd5fcf4ee4f7692fa958fb669f70cd5c39063102f`. The official file has
`fd8599fefdb9e517a2145a976042a5345ce1ac1326413da53df290aa13157b48`.

## Do not trust us, check it

No firmware is offered here for download. You build it yourself from the manufacturer's file:

```
uv run ggs_direct.py build --ha homeassistant.local
```

- Any file other than the official one is refused (SHA-256 `85debac6096bf406fb27b3b898955b5b2a38fad448f3125257f80e09246fce31`).
- The same address always gives the same file. For `homeassistant.local` its SHA-256 is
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

All of this on one controller (for the plug see [above](#s-station-plug)) with hardware 2.4 and firmware 3.23, on 29 December 2026.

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

They use a simulated controller and plug. The tests that need the official firmware are skipped until `install` or `build`
has downloaded both files.

## License and credits

MIT, see [LICENSE](LICENSE). The manufacturer's firmware is not part of this repository.

The Bluetooth message format in `ggs_ble/` comes from
[cr0ssn0tice/Spider-Farmer-GGS-Controller-MQTT](https://github.com/cr0ssn0tice/Spider-Farmer-GGS-Controller-MQTT)
(MIT License).

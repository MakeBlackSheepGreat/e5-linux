# NX302J Bluetooth management repair

This directory supplies the missing delivery metadata for the upstream
`unisoc-bluetooth` management service. It preserves the installed service,
RPC helper, Python implementation and event bridge byte-for-byte.

The repair archive contains only:

- `usr/sbin/unisoc-bluetooth`, unchanged bytes, mode `0755`
- `usr/libexec/rpcd/unisoc-bluetooth`, unchanged bytes, mode `0755`
- `etc/init.d/unisoc-bluetooth`, unchanged bytes, mode `0755`
- `etc/rc.d/S65unisoc-bluetooth -> ../init.d/unisoc-bluetooth`
- `etc/rc.d/K15unisoc-bluetooth -> ../init.d/unisoc-bluetooth`

It deliberately does not include `unisoc-bt-transport`, `e5-bt`, a firmware
payload, a module, an HCI device operation or a second controller. The
existing `e5-bt` service remains the sole owner of `ttyBT0` and `hci0`.

## Build

Run against an extracted NX302J OpenWrt root, preferably inside WSL/Linux so
the extracted archive retains POSIX modes:

```sh
python3 build.py build \
  --root /path/to/nx302j/root \
  --output /path/to/nx302j-bt-management.tgz
```

The builder refuses another board profile, missing upstream files, unexpected
launcher/RPC/init implementations, or symlinked source paths. It does not
modify the source root.

Verify the output without extracting it:

```sh
python3 build.py verify --archive /path/to/nx302j-bt-management.tgz
```

After extracting the delta into the Linux root, verify permissions and links:

```sh
python3 build.py check --root /path/to/nx302j/root
```

## Offline tests

```sh
python3 -m unittest -v test_build.py
```

The tests inspect tar metadata, byte preservation, deterministic output,
wrong-board rejection, upstream drift rejection and the single-controller
rule. They do not open a device, network socket, UART or HCI node.

## Startup audit

The upstream service starts `/usr/sbin/unisoc-bluetooth`; it does not directly
run `btattach`, the legacy controller init, or `unisoc-bt-transport`. In the upstream
daemon, `Gateway.transport()` calls the transport init only when BlueZ's
`GetManagedObjects` snapshot has no matching adapter. With `bluetoothd`
already exporting normal `hci0`, it selects `hci0` and returns. `activate()`
then calls `Bluez.power(True)`, which returns immediately when BlueZ already
reports `Powered=true`. A normal management start therefore does not power
cycle or reinitialize the controller.

The risk boundary is a missing or mismatched BlueZ adapter snapshot while
`hci0` exists in sysfs. In that state the upstream code falls through to
`unisoc-bt-transport`, whose board path may reinitialize the controller. Do not
start the management service through that path. The repair archive does not
start any process or change `autostart`, and it does not touch an already
healthy controller.

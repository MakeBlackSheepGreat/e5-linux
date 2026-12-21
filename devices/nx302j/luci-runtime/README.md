# NX302J LuCI runtime contract tools

This directory contains an offline checker and non-destructive deployer for
the LuCI pages, menus, ACLs and browser resources used by the changxing60
interface.

## Contract

The generator derives 22 routable pages from the effective changxing60 staged
menus:

| Group | Count | Source |
| --- | ---: | --- |
| `mu300` | 17 | 13 views in `openwrt/luci-app-t551m/root/usr/share/luci/menu.d/luci-app-mu300.json`, plus `e5-cpu`, `e5-nv`, `e5-sounds` and `unisoc-euicc` in the same package |
| `e5-bluetooth` | 1 | `openwrt/overlay/usr/share/luci/menu.d/luci-app-e5-bluetooth.json` |
| `e5-infoscreen` | 3 | `settings` from the frozen e5-infoscreen base interface, plus `navigation` and `wallpapers` emitted by `devices/common/infoscreen/stage.py` |
| `unisoc-ota` | 1 | `admin/system/unisoc-ota` from `installer/runtime/luci-app-unisoc-ota` |
| **Total** | **22** | |

The counting scope is every unique menu entry whose action type is `view`
after the changxing60 staging and cleanup steps. Container entries such as
`firstchild`, aliases, functions, calls and templates are excluded. The
obsolete `admin/services/e5-sms` menu and page removed by
`e5-linux/devices/t551m/ui-cleanup.py` are excluded. OpenWrt base menus from
`luci-base`, `luci-mod-*` and Aurora are outside this custom contract.

The e5-infoscreen base package is copied into the image by
`openwrt/build-rootfs.sh` from the sibling `e5-infoscreen/root` tree. Its
`admin/services/e5-infoscreen/settings` route is included once through the
frozen interface, and `admin/modem/settings` is already one of the 13
`luci-app-mu300.json` views. The earlier 21-page count already included all
three infoscreen views, including `settings`, and omitted the OTA page. The
extra page in the 22-page count is `admin/system/unisoc-ota`.

At fixed commit `e12e6b0`, `devices/changxing60/stage.py` delegates to
`devices/m8/stage.py` and `devices/t551m/ui.py`, which stages
`openwrt/luci-app-t551m` and then runs `devices/t551m/ui-cleanup.py` and
`devices/common/infoscreen/stage.py`. `devices/m8/prepare-root.py` and
`openwrt/build-rootfs.sh` both call `installer/stage-ota.py`, which copies
`installer/runtime/luci-app-unisoc-ota`. That submodule is pinned by
`e12e6b0` to `e59c3f3bc4341fbbe45cf1529031d35c0a5e3c25`, so initialize the
`installer` submodule before generating the contract. The older tracked
`openwrt/luci-app-unisoc-ota` package copy has the same menu route, while the
effective changxing60 staging uses the runtime copy for the OTA menu, ACL,
view and `unisoc-ota/errors.js` resource.

The recorded live inventory contains both the settings and OTA routes, so
neither is inferred or invented. Its OTA JavaScript and ACL predate the
runtime copy, so the checklist reports the OTA page as divergent and its ACL
as `missing_grants`. That is a grant/content divergence on the recorded
device, not an extra or missing route.

The `forward.css` file is kept as an upstream view resource even though the
current `forward.js` does not reference it directly.

Menu, ACL and local JavaScript dependencies are read from:

- `e5-linux/openwrt/luci-app-t551m/`
- `e5-linux/openwrt/overlay/`
- `e5-linux/installer/runtime/luci-app-unisoc-ota/`
- `e5-linux/devices/common/infoscreen/`

The infoscreen menu and ACL route/grant values are frozen in `luci_contract.py`
and tested against the recorded interface. The `navigation` and `wallpapers`
menu and ACL files are emitted by `devices/common/infoscreen/stage.py` and
read from its checked-in expectations.

## Recorded route diff

`checklist` now reports a `route_diff` object and a `Route diff` section. For
`artifacts/logs/20261218-live-inventory.json` the baseline has 22 view routes,
18 match, four exact routes are absent, and one NX-scope route is extra:

| Baseline route | Recorded NX state | Treatment |
| --- | --- | --- |
| `admin/modem/nv` | missing | safe read-only view and status-only ACL are supplied by this tool |
| `admin/modem/sounds` | missing | upstream public sounds view and ACL are deployed by this tool |
| `admin/system/android` | missing | upstream permanent/temporary boot is not deployed; `luci-align` supplies `admin/system/nxboot` as the bounded substitution |
| `admin/services/e5-bluetooth` | substituted | NX `admin/services/bluetooth` -> `unisoc-bluetooth/settings` is active; duplicate E5 Bluetooth settings are skipped |
| `admin/services/bluetooth` | extra | NX vendor ubus Bluetooth page |

The three infoscreen routes are all matched in the recorded inventory:
`admin/services/e5-infoscreen/settings`, `.../navigation` and
`.../wallpapers`. Settings is intentionally divergent in content because the
NX page trims desktop-only controls; navigation and wallpapers are exact.

## NX board adaptation

- `view/mu300/nv.js` is replaced by `assets/mu300/nv-readonly.js`. It declares
  only `e5-nv.status`, refuses to display data unless the backend returns
  `ok=true` and `read_only=true`, and shows an explicit unavailable state when
  the object is absent. `e5-nv.json` grants only `status` read access and an
  empty `write` object.
- `view/mu300/sounds.js` and `e5-sounds.json` follow the upstream public
  changxing60 implementation. The retired NX read-only availability stub is
  replaced when it matches the recorded digest, and an old status-only
  `e5-sounds` ACL is merged up to the upstream public grants.
- Upstream `view/mu300/boot.js` and the `admin/system/android` menu entry are
  never deployed. The shared `mu300/boot-controls.js` is deployed because it
  calls `mu300dash.act`, whose `os` actions resolve through the NX-safe
  `/opt/e5/e5-next-boot` helper. When the `luci-align`
  `admin/system/nxboot` menu, `luci-app-nxboot` ACL and `nxboot/switch` view
  are present, the checklist marks the Android route as `custom_substitution`
  and removes it from `effective_missing`.
- Upstream `e5-bluetooth/settings.js` is reused as-is only when no NX vendor
  substitution is active. On NX, the vendor ubus page remains the single
  Bluetooth settings entry.
- 当前 NX302J `bt-lts.py` 已部署上游 `admin/services/e5-bluetooth` 菜单、ACL
  和视图，并将厂商 `admin/services/bluetooth` 菜单内容置为 `{}`。新候选会
  因厂商菜单路由消失而自动选择上游蓝牙页面，厂商 RPC 和视图文件继续保留。
- The known upstream NV view and its shared ACL role are upgraded to the
  read-only version above. Unknown divergent NV view files block `--apply`
  for manual review. Foreign roles in the same ACL file are retained.
- The retired NX sounds probe view is replaced by the upstream public
  `view/mu300/sounds.js`, while the public `e5-sounds` ACL grants are merged
  without removing foreign roles.

## Commands

Print the source contract:

```powershell
python -B -X utf8 e5-linux/devices/nx302j/luci-runtime/luci_runtime.py contract
```

Inspect the recorded live inventory without connecting to a device:

```powershell
python -B -X utf8 e5-linux/devices/nx302j/luci-runtime/luci_runtime.py checklist `
  --inventory artifacts/logs/20261218-live-inventory.json
```

Add `--format markdown` to print the route diff and page table together.

Inspect an unpacked offline root:

```powershell
python -B -X utf8 e5-linux/devices/nx302j/luci-runtime/luci_runtime.py checklist `
  --target C:\offline\root --format markdown
```

Plan a deployment. This command performs no writes:

```powershell
python -B -X utf8 e5-linux/devices/nx302j/luci-runtime/luci_runtime.py deploy `
  --target C:\offline\root
```

Apply only to an explicitly selected offline root:

```powershell
python -B -X utf8 e5-linux/devices/nx302j/luci-runtime/luci_runtime.py deploy `
  --target C:\offline\root --apply
```

The apply path requires `etc/openwrt_release`, rejects a filesystem root,
rejects symlinks and path escapes, uses temporary files plus `os.replace`, and
rolls back earlier writes if a later write fails. It never restarts a service,
invokes rpcd, writes a block device or modifies package state.

## Merge policy

- A missing ordinary page or resource is copied from the contract source.
- The known upstream NV page and its shared ACL role are replaced with the
  read-only adapter in `assets/`. Unknown divergent NV views block the
  transaction.
- The retired NX sounds availability stub is replaced with the upstream public
  sounds view. The public `e5-sounds` ACL receives its upstream read and write
  grants; existing custom grants are preserved.
- An existing menu file receives only absent route keys. Every foreign or
  divergent key remains unchanged. The unsafe `admin/system/android` route is
  excluded from generated menus.
- Ordinary ACL files receive a recursive union of missing grants and roles.
  Existing custom methods and permissions are retained. The dedicated
  `e5-nv` role is normalized to status-only read access with `write: {}`;
  `e5-sounds` follows the upstream public ACL.
- `mu300/boot.js` is always skipped. `mu300/boot-controls.js` is deployed for
  the upstream dashboard, while the bounded `luci-align` `nxboot` substitution
  remains the dedicated Android switching page.
- Target-only modules and pages are retained. This includes NX `buttons.js`,
  `nfc.js`, `product-form.js`, `refresh.js`, `wifi-ciphers.js`, charge and Wi-Fi
  sleep pages, and `nxboot` pages.
- The NX `unisoc-bluetooth/settings` implementation is recognized as a custom
  substitution for upstream `e5-bluetooth/settings`. The upstream menu, ACL and
  page are skipped only when its menu route, ACL role and view file are all
  present.

Recommended offline order for a complete NX candidate: run
`luci-align/stage.py --root ROOT` first for `e5-nv`, `e5-cpu` and `nxboot`, then
run `luci-runtime.py deploy --target ROOT --apply` for remaining routes, the
read-only NV upgrade and any retired sounds probe migration. Both commands
operate only on an explicitly selected offline root.

## Runtime-only checks

Offline inspection cannot prove that LuCI accepts the files. The output keeps
these checks pending:

- authenticated route resolution and page rendering
- HTTP 200 and correct MIME type for each local resource
- rpcd/ubus presence and methods for `e5-cpu`, `e5-nv` and `e5-sounds`
- ACL enforcement: `e5-cpu` and `e5-sounds` read/write; `e5-nv` status read
  with no write grant

An optional `--runtime-evidence` JSON document can mark checks verified. Its
top-level keys are `routes`, `assets`, `acl` and `ubus`. Evidence is reported
with each check and is not inferred from offline file presence.

## Tests

All tests use standard-library `unittest` and temporary offline roots:

```powershell
python -B -X utf8 -m unittest discover `
  -s e5-linux/devices/nx302j/luci-runtime/tests -p "test_*.py" -v
```


# Pinned MU300 compatibility inputs

These files are the small MU300 subset still consumed by NX302J legacy
compatibility builders and offline regression tests. They are vendored here so
the E5-based adaptation no longer requires a local `mu300-linux` checkout.

Current `devices/nx302j/stage.py` no longer replaces the public
`luci-app-t551m` `mu300dash`. The vendored `rpcd/mu300dash` remains only for
historical compatibility-layer verification and old-runtime reconstruction.

The source commit and per-file SHA256 values are recorded in
`PROVENANCE.json`. Do not edit these files in place. Update the source commit,
copy the reviewed inputs again, and regenerate the provenance manifest.

Included content:

- `rpcd/mu300dash` and `rpcd/mu300-charge`
- `unisoc-modem/device-usb` and `unisoc-modem/hotspot.uc`
- `acl/luci-app-mu300.json`
- `bin/mu300-at`
- the six charger/FGU patches used by `charge-recovery-lts.py`

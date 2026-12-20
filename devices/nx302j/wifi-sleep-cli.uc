#!/usr/bin/ucode
// DEPRECATED compatibility placeholder for old NX302J Wi-Fi sleep roots.
// mu300dash now calls the upstream event-driven CLI directly:
// /usr/libexec/unisoc-modem/wifi-sleep {get|set <minutes>}.
// The service and policy live in unisoc-wifi-sleep, not in nx-hotspot.uc.
print('{"ok":false,"error":"deprecated_use_upstream_wifi_sleep"}\n');

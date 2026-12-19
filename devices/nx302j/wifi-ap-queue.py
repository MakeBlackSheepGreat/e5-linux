from pathlib import Path
import sys


def apply(module):
    """Wake the queue left stopped by iface_open when the AP becomes ready."""
    module = Path(module)
    cfg = module / 'common/cfg80211.c'
    source = cfg.read_bytes()
    start = b'int sprd_cfg80211_start_ap('
    end = b'int sprd_cfg80211_change_beacon('
    if source.count(start) != 1 or source.count(end) != 1:
        raise ValueError('Ambiguous SC2355 start_ap boundary')
    i, j = source.index(start), source.index(end)
    region = source[i:j]
    old = b'''	if (ret)
		netdev_err(ndev, "%s failed to start AP!\\n", __func__);

	netif_carrier_on(ndev);'''
    new = b'''	if (ret) {
		netdev_err(ndev, "%s failed to start AP!\\n", __func__);
	} else {
		netif_carrier_on(ndev);
		/* AP open defers TX until firmware accepts START_AP. */
		if (vif->wdev.iftype == NL80211_IFTYPE_AP)
			netif_wake_queue(ndev);
	}'''
    iface = (module / 'common/iface.c').read_bytes()
    deferred = b'''if (!ret && vif->wdev.iftype == NL80211_IFTYPE_AP) {
		netif_carrier_off(ndev);
		return 0;'''
    if (deferred not in iface
            or region.count(b'ret = sprd_start_ap(') != 1):
        raise ValueError('Unexpected AP lifecycle')
    if region.count(new) == 1 and old not in region:
        return
    if region.count(old) != 1 or b'netif_wake_queue(' in region:
        raise ValueError('Inspect changed SC2355 TX flow first')
    cfg.write_bytes(source[:i] + region.replace(old, new) + source[j:])


if __name__ == '__main__':
    apply(sys.argv[1])

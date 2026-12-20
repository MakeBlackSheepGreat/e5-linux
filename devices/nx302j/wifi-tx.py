#!/usr/bin/env python3
"""NX302J (SC2355 over SDIO): keep ordinary AP multicast on the data queue.

devices/common/wifi-tx.py is the E5's version of this fix.  It cannot be used
here unchanged, for two reasons found by reading this board's sc2355/tx.c:

  * the call site is shaped differently.  The E5 tree has

        if (!tx_mc_pkt(skb, ndev))
            return NETDEV_TX_OK;

    while this tree gates it on the ethertype:

        if (ethhdr->h_proto == htons(ETH_P_IPV6) && !tx_mc_pkt(skb, ndev))
            return NETDEV_TX_OK;

  * this tree already carries an earlier partial fix inside tx_mc_pkt():

        if (hif->hw_type == SPRD_HW_SC2355_PCIE)
            return 1;

    with the comment "PCIe AP multicast belongs to the flow-controlled data
    queue, like IPv4 multicast. CMD_TX_DATA can reject valid bursts (observed
    after six frames on F50 firmware) ... Keep the SDIO workaround until its
    transport is validated separately."

    This board probes as `sprd,sc2355-sdio-wifi`, so hw_type is SDIO and that
    early return never fires: every AP multicast frame is still handed to
    sprd_xmit_data2cmd_wq() -> CMD_TX_DATA, which has no business-packet
    backpressure.  That is the same defect the E5 fixed; only the PCIe half was
    ever fixed here.

What this removes (all three are only reachable through each other):
  tx_is_multicast_mac_addr(), tx_mc_pkt_checksum(), tx_mc_pkt()

and the single call site.  Unicast and STA paths are untouched; DHCP / VoWiFi /
RTSP keep their dedicated handling in tx_filter_ip_pkt(), which the frame now
reaches instead of being consumed by the command queue.

Deliberately not done: no retry poller, no checksum recomputation change, no
per-frame logging.  If a multicast burst is lost the fix is the queue, not a
timer.
"""
from pathlib import Path
import re

MARKER = 'NX302J: AP multicast uses the flow-controlled data queue'

HELPERS = ('tx_is_multicast_mac_addr', 'tx_mc_pkt_checksum', 'tx_mc_pkt')

CALL_OLD = ('\tif (ethhdr->h_proto == htons(ETH_P_IPV6) && !tx_mc_pkt(skb, ndev))\n'
            '\t\treturn NETDEV_TX_OK;\n')

CALL_NEW = ('\t/* ' + MARKER + '\n'
            '\t * This board is SDIO, so the PCIe early return in the removed multicast\n'
            '\t * helper never fired and AP multicast went to CMD_TX_DATA, which has no\n'
            '\t * business-packet backpressure. Fall through to the IP filter instead:\n'
            '\t * DHCPv6/VoWiFi keep their dedicated command handling and ordinary\n'
            '\t * IPv6 multicast reaches the group BK data queue.\n'
            '\t */\n')

# In-tree layout (what devices/common/wifi-tx.py assumes), then the standalone
# module tree this board is actually built from.
LAYOUTS = ('drivers/unisoc_platform/sprd_wlan_combo/sc2355/tx.c',
           'sc2355/tx.c')


def tx_source(root):
    root = Path(root)
    for relative in LAYOUTS:
        candidate = root / relative
        if candidate.is_file():
            return candidate
    raise ValueError('sc2355/tx.c not found under ' + str(root)
                     + ' (looked for: ' + ', '.join(LAYOUTS) + ')')


def apply(root):
    path = tx_source(root)
    text = path.read_text()
    if MARKER in text:
        for name in HELPERS:
            if re.search(r'\b' + name + r'\(', text):
                raise ValueError('Partial SC2355 SDIO multicast adaptation: ' + name)
        if CALL_OLD in text:
            raise ValueError('Call site still present after adaptation')
        return

    start = text.index('static int tx_is_multicast_mac_addr(')
    end = text.index('static int tx_filter_ip_pkt(', start)
    block = text[start:end]
    # Each helper is defined once and (except the entry point) called once.
    for name in HELPERS:
        expected = 1 if name == 'tx_mc_pkt' else 2
        if len(re.findall(r'\b' + name + r'\(', block)) != expected:
            raise ValueError('Unexpected SC2355 multicast helper shape: ' + name)
    if text.count(CALL_OLD) != 1:
        raise ValueError('Unexpected SC2355 SDIO multicast call site')

    text = text[:start] + text[end:]
    text = text.replace(CALL_OLD, CALL_NEW, 1)

    for name in HELPERS:
        if re.search(r'\b' + name + r'\(', text):
            raise ValueError('Remaining SC2355 multicast helper reference: ' + name)
    path.write_text(text)


if __name__ == '__main__':
    import argparse
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('kernel', type=Path)
    apply(parser.parse_args().kernel)

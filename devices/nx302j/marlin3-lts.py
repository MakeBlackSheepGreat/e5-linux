"""NX302J fixes for linux-lts-e5 6.18.54, offline tree only."""
from pathlib import Path
import sys


def prepare(root):
    root = Path(root).resolve()
    if root == Path(root.anchor) or (root/'Makefile').read_text().splitlines()[1:4] != [
            'VERSION = 6', 'PATCHLEVEL = 18', 'SUBLEVEL = 54']:
        raise ValueError('Expected linux-lts-e5 6.18.54')
    paths = [root / f for f in ('drivers/bluetooth/btsprd.c', 'include/net/bluetooth/hci.h',
                                'net/bluetooth/hci_event.c')]
    original = [p.read_text() for p in paths]
    bt, header, event = original
    if 'HCI_QUIRK_MARLIN3_LINK_POLICY' in header:
        raise ValueError('Already patched or inconsistent tree')
    start = bt.index('\tif (btsprd_send_fw(hdev, SPRD_OP_PSKEY')
    end = bt.index('\tbt_dev_info(hdev, "sprd: marlin3 configured',start)
    bt = bt[:start] + '''	int err;

	err = btsprd_send_fw(hdev, SPRD_OP_PSKEY, SPRD_PSKEY_FW, 176, "pskey");
	if (err)
		return err;
	err = btsprd_send_fw(hdev, SPRD_OP_RF, SPRD_RF_FW, 252, "rf");
	if (err)
		return err;
	err = btsprd_send(hdev, SPRD_OP_CORE_ENABLE, core_enable, sizeof(core_enable),
			  "core enable");
	if (err)
		return err;
	hci_set_quirk(hdev, HCI_QUIRK_MARLIN3_LINK_POLICY);
''' + bt[end:]
    bt = bt.replace('the controller stays on its defaults', 'setup aborted')
    anchor = '\t__HCI_NUM_QUIRKS,'
    if header.count(anchor) != 1:
        raise ValueError('Unknown HCI quirk enumeration')
    header = header.replace(anchor, '\tHCI_QUIRK_MARLIN3_LINK_POLICY,\n\n' + anchor)
    start = event.index('static u8 hci_cc_write_def_link_policy(')
    insert = event.index('\tif (rp->status)\n\t\treturn rp->status;', start)
    if insert >= event.index('\n}', start):
        raise ValueError('Unknown HCI response handler')
    event = event[:insert] + '''	/* Some Marlin3 firmware advertises modes it refuses to enable. */
	if (rp->status == HCI_ERROR_INVALID_PARAMETERS &&
	    hci_test_quirk(hdev, HCI_QUIRK_MARLIN3_LINK_POLICY)) {
		bt_dev_warn(hdev, "Marlin3 kept the default link policy");
		return 0;
	}

''' + event[insert:]
    for path, text in zip(paths, (bt, header, event)):
        path.write_text(text)


if __name__ == '__main__':
    prepare(sys.argv[1])


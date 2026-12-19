"""Static safety checks for the future Linux-device SELinux probe."""
from pathlib import Path
import unittest


HERE = Path(__file__).resolve().parent
PROBE = HERE / "probe-readonly.sh"


class ProbeReadOnly(unittest.TestCase):
    def test_probe_never_changes_device_state(self):
        text = PROBE.read_text(encoding="utf-8")
        forbidden = (
            "setenforce 0",
            "setenforce 1",
            " > /sys",
            " >> /sys",
            "mount -t selinuxfs",
            "insmod ",
            "modprobe ",
            "rmmod ",
            "sysctl -w",
            "echo 1 >",
        )
        for item in forbidden:
            self.assertNotIn(item, text, item)

    def test_probe_covers_requested_read_only_evidence(self):
        text = PROBE.read_text(encoding="utf-8")
        for item in (
            "/sys/fs/selinux",
            "/sys/fs/selinux/enforce",
            "/sys/kernel/security/lsm",
            "getenforce",
            "/proc/config.gz",
            "/lib/apk/db/installed",
            "/etc/apk/world",
            "dmesg",
            "logread",
        ):
            self.assertIn(item, text, item)


if __name__ == "__main__":
    unittest.main()

"""Offline tests for the transactional NX302J Wi-Fi source patcher."""

from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import textwrap
import unittest
from unittest import mock

import nx_offline
import wifi_timeout_patch as patcher


CFG_TEMPLATE = b"""\
#include <stddef.h>
struct wdev { int iftype; };
struct vif { struct wdev wdev; };
struct net_device { int unused; };
int sprd_start_ap(struct vif *vif, struct net_device *ndev);

int sprd_cfg80211_start_ap(struct vif *vif, struct net_device *ndev)
{
\tint ret;
\tret = sprd_start_ap(vif, ndev);
__AP_QUEUE_OLD__
\t/* AP_HARNESS_END */
\treturn ret;
}

int sprd_cfg80211_change_beacon(struct vif *vif)
{
\treturn vif == NULL;
}
"""

TX_TEMPLATE = b"""\
static int tx_is_multicast_mac_addr(const unsigned char *addr)
{
\treturn addr[0] & 1;
}

static int tx_filter_ip_pkt(struct sk_buff *skb, struct net_device *ndev,
\t\t\t    struct sprd_vif *vif)
{
\tint is_data2cmd = 0;
\tint is_dns = 0;
\tint is_ipv4_dhcp = 0;
\tint is_ipv6_dhcp = 0;
\tint is_vowifi2cmd = 0;
\tint is_alive_rtsp = 0;
__ARP_OLD__
\t\treturn 0;
\t}
__DNS_OLD__
\t\treturn 0;
\t}
\treturn 1;
}

static void sc2355_poll_tx(void)
{
\twhile (1) {
__COND_OLD__
}
"""

SDIO_TEMPLATE = b"""\
#include <stddef.h>
struct pop_work { void *head; void *tail; };
void sc2355_handle_pop_list(void *data);
void *sprd_alloc_work(unsigned long size);
int sc2355_add_topop_list(unsigned long long head)
{
\tstruct pop_work pop_work = { NULL, NULL };
\tvoid *misc_work;
\tpop_work.head = (void *)head;
\tmisc_work = sprd_alloc_work(sizeof(pop_work));
__COMPLETION_OLD__
\tsc2355_handle_pop_list(&pop_work);
\treturn 0;
}
"""


def make_fixture(root: Path, *, layout: str = "short") -> dict[str, bytes]:
    if layout == "short":
        prefix = ""
    else:
        prefix = "drivers/unisoc_platform/sprd_wlan_combo/"
    cfg = CFG_TEMPLATE.replace(b"__AP_QUEUE_OLD__", patcher.AP_QUEUE_OLD)
    tx = (
        TX_TEMPLATE.replace(b"__ARP_OLD__", patcher.ARP_OLD)
        .replace(b"__DNS_OLD__", patcher.DNS_OLD)
        .replace(b"__COND_OLD__", patcher.COND_RESCHED_OLD)
    )
    sdio = SDIO_TEMPLATE.replace(b"__COMPLETION_OLD__", patcher.COMPLETION_OLD)
    files = {
        prefix + "common/cfg80211.c": cfg,
        prefix + "sc2355/tx.c": tx,
        prefix + "sc2355/sdio.c": sdio,
    }
    for relative, data in files.items():
        path = root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
    return files


def compile_and_run(test: unittest.TestCase, directory: Path, name: str, source: str) -> None:
    compiler = shutil.which("gcc") or shutil.which("cc") or shutil.which("clang")
    if compiler is None:
        test.skipTest("no host C compiler available for extracted branch test")
    source_path = directory / f"{name}.c"
    binary_path = directory / (f"{name}.exe" if os.name == "nt" else name)
    source_path.write_text(textwrap.dedent(source), encoding="ascii")
    result = subprocess.run(
        [compiler, "-std=c99", "-Wall", "-Wextra", "-Werror", str(source_path), "-o", str(binary_path)],
        capture_output=True,
        text=True,
    )
    test.assertEqual(result.returncode, 0, result.stderr)
    run = subprocess.run([str(binary_path)], capture_output=True, text=True)
    test.assertEqual(run.returncode, 0, run.stderr or run.stdout)


class SourcePatchTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.base = Path(self.temporary.name)
        self.source = self.base / "source"
        self.source.mkdir()
        self.state = self.base / "state"
        self.originals = make_fixture(self.source)

    def snapshot(self) -> dict[str, bytes]:
        return {
            relative: (self.source / relative).read_bytes()
            for relative in self.originals
        }

    def test_check_finds_all_exact_anchors_without_writing(self) -> None:
        before = self.snapshot()
        report = patcher.check(self.source)
        self.assertEqual(report["status"], "patchable")
        self.assertEqual(len(report["patches"]), 5)
        self.assertEqual({item["state"] for item in report["patches"]}, {"pending"})
        self.assertEqual(self.snapshot(), before)
        self.assertFalse(self.state.exists())

    def test_apply_patch_content_and_manifest_then_rollback(self) -> None:
        outcome = patcher.apply(self.source, self.state)
        self.assertEqual(outcome, "applied")
        cfg = (self.source / "common/cfg80211.c").read_bytes()
        tx = (self.source / "sc2355/tx.c").read_bytes()
        sdio = (self.source / "sc2355/sdio.c").read_bytes()
        self.assertIn(b"netif_wake_queue(ndev);", cfg)
        self.assertIn(b"if (vif->wdev.iftype == NL80211_IFTYPE_AP)", cfg)
        self.assertNotIn(patcher.AP_QUEUE_OLD, cfg)
        self.assertEqual(tx.count(b"cond_resched();"), 1)
        self.assertIn(b"AP ARP uses the flow-controlled data queue", tx)
        self.assertIn(b"ordinary AP DNS uses the data queue", tx)
        self.assertIn(b"!is_vowifi2cmd && !is_alive_rtsp", tx)
        self.assertIn(b"sc2355_handle_pop_list(&pop_work);", sdio)
        self.assertIn(b"return 0;", sdio)
        self.assertNotIn(patcher.COMPLETION_OLD, sdio)

        manifest = json.loads((self.state / "manifest.json").read_text("ascii"))
        self.assertEqual(manifest["phase"], "applied")
        self.assertEqual(len(manifest["files"]), 3)
        for entry in manifest["files"]:
            backup = self.state / entry["backup"]
            self.assertEqual(nx_offline.sha256(backup.read_bytes()), entry["original_sha256"])
            patched = (self.source / entry["path"]).read_bytes()
            self.assertEqual(nx_offline.sha256(patched), entry["patched_sha256"])
        report = patcher.check(self.source, self.state)
        self.assertEqual(report["status"], "patched")
        self.assertTrue(report["rollback_ready"])
        self.assertEqual(patcher.rollback(self.source, self.state), "rolled-back")
        self.assertEqual(self.snapshot(), self.originals)
        self.assertFalse(self.state.exists())

    def test_apply_is_idempotent_with_manifest(self) -> None:
        patcher.apply(self.source, self.state)
        after = self.snapshot()
        self.assertEqual(patcher.apply(self.source, self.state), "already-applied")
        self.assertEqual(self.snapshot(), after)

    def test_all_patched_without_manifest_is_reported_not_rewritten(self) -> None:
        patched = {}
        for patch in patcher.PATCHES:
            relative = next(
                path
                for path in self.originals
                if path.endswith(patch.layouts[0].split("/sprd_wlan_combo/")[-1])
                or path.endswith(patch.layouts[-1])
            )
            data = patched.get(relative, self.originals[relative])
            patched[relative] = data.replace(patch.old, patch.new, 1)
        for relative, data in patched.items():
            (self.source / relative).write_bytes(data)
        self.assertEqual(
            patcher.apply(self.source, self.state),
            "already-applied-without-manifest",
        )
        self.assertFalse(self.state.exists())

    def test_unknown_anchor_refuses_entire_apply(self) -> None:
        sdio = self.source / "sc2355/sdio.c"
        sdio.write_bytes(sdio.read_bytes().replace(b"return -1;", b"return -2;", 1))
        before = self.snapshot()
        with self.assertRaises(nx_offline.OfflineError):
            patcher.check(self.source)
        with self.assertRaises(nx_offline.OfflineError):
            patcher.apply(self.source, self.state)
        self.assertEqual(self.snapshot(), before)
        self.assertFalse(self.state.exists())

    def test_ambiguous_anchor_is_rejected(self) -> None:
        cfg = self.source / "common/cfg80211.c"
        data = cfg.read_bytes()
        cfg.write_bytes(data.replace(patcher.AP_QUEUE_OLD, patcher.AP_QUEUE_OLD + b"\n" + patcher.AP_QUEUE_OLD))
        with self.assertRaises(nx_offline.OfflineError):
            patcher.check(self.source)

    def test_failure_during_second_replace_recovers_first_file(self) -> None:
        real_replace = patcher.replace_atomic
        calls = {"count": 0, "failed": False}

        def flaky(path: Path, data: bytes, mode: int) -> None:
            calls["count"] += 1
            if calls["count"] == 2 and not calls["failed"]:
                calls["failed"] = True
                raise OSError("injected replacement failure")
            real_replace(path, data, mode)

        with mock.patch.object(patcher, "replace_atomic", side_effect=flaky):
            with self.assertRaises(OSError):
                patcher.apply(self.source, self.state)
        self.assertTrue(calls["failed"])
        self.assertEqual(self.snapshot(), self.originals)
        self.assertFalse(self.state.exists())

    def test_rollback_refuses_to_overwrite_post_apply_edit(self) -> None:
        patcher.apply(self.source, self.state)
        cfg = self.source / "common/cfg80211.c"
        user_edit = cfg.read_bytes() + b"\n/* local post-apply edit */\n"
        cfg.write_bytes(user_edit)
        with self.assertRaises(nx_offline.OfflineError):
            patcher.rollback(self.source, self.state)
        self.assertEqual(cfg.read_bytes(), user_edit)
        self.assertTrue(self.state.exists())
        self.assertFalse(patcher.check(self.source, self.state)["rollback_ready"])

    def test_state_inside_source_or_reused_is_refused(self) -> None:
        with self.assertRaises(nx_offline.OfflineError):
            patcher.apply(self.source, self.source / ".state")
        with self.assertRaises(nx_offline.OfflineError):
            nx_offline.safe_path(self.source, "../outside")
        with self.assertRaises(nx_offline.OfflineError):
            nx_offline.safe_path(self.source, r"..\outside")
        with self.assertRaises(nx_offline.OfflineError):
            nx_offline.safe_path(self.source, "C:/outside")
        patcher.apply(self.source, self.state)
        other = self.base / "other"
        other.mkdir()
        with self.assertRaises(nx_offline.OfflineError):
            patcher.apply(self.source, other)

    def test_long_in_tree_layout_is_supported(self) -> None:
        long_source = self.base / "long-source"
        long_source.mkdir()
        make_fixture(long_source, layout="long")
        self.assertEqual(patcher.apply(long_source, self.base / "long-state"), "applied")
        self.assertEqual(patcher.check(long_source)["status"], "patched")

    def test_symlink_source_component_is_refused_when_supported(self) -> None:
        outside = self.base / "outside"
        outside.mkdir()
        target = outside / "tx.c"
        target.write_bytes(self.originals["sc2355/tx.c"])
        tx = self.source / "sc2355/tx.c"
        tx.unlink()
        try:
            tx.symlink_to(target)
        except OSError as error:
            self.skipTest(f"symlink creation unavailable: {error}")
        with self.assertRaises(nx_offline.OfflineError):
            patcher.check(self.source)

    def test_extracted_ap_queue_branches_execute_correctly(self) -> None:
        patcher.apply(self.source, self.state)
        cfg = (self.source / "common/cfg80211.c").read_text("ascii")
        block = cfg[cfg.index("\tif (ret) {") : cfg.index("\t/* AP_HARNESS_END */")]
        program = f"""
        #include <assert.h>
        static int errors;
        static int carrier;
        static int wakes;
        struct ndev {{ int unused; }};
        struct wdev {{ int iftype; }};
        struct vif {{ struct wdev wdev; }};
        #define NL80211_IFTYPE_AP 1
        #define netdev_err(ndev, fmt, ...) ((void)(ndev), errors++)
        #define netif_carrier_on(ndev) ((void)(ndev), carrier++)
        #define netif_wake_queue(ndev) ((void)(ndev), wakes++)
        static void run(int ret, int is_ap) {{
            struct ndev *ndev = 0;
            struct vif value;
            struct vif *vif = &value;
            vif->wdev.iftype = is_ap ? NL80211_IFTYPE_AP : 2;
            errors = carrier = wakes = 0;
        {textwrap.indent(block, "    ")}
        }}
        int main(void) {{
            run(0, 1); assert(carrier == 1 && wakes == 1 && errors == 0);
            run(0, 0); assert(carrier == 1 && wakes == 0 && errors == 0);
            run(-1, 1); assert(carrier == 0 && wakes == 0 && errors == 1);
            run(-1, 0); assert(carrier == 0 && wakes == 0 && errors == 1);
            return 0;
        }}
        """
        compile_and_run(self, self.base, "ap_queue", program)

    def test_extracted_sdio_oom_branch_reclaims_and_returns_zero(self) -> None:
        patcher.apply(self.source, self.state)
        sdio = (self.source / "sc2355/sdio.c").read_text("ascii")
        function = sdio[sdio.index("int sc2355_add_topop_list(") : sdio.rindex("}") + 1]
        program = f"""
        #include <assert.h>
        #include <stddef.h>
        struct pop_work {{ void *head; void *tail; }};
        static int reclaimed;
        static int allocate_work;
        #define pr_err(...) ((void)0)
        static void *sprd_alloc_work(unsigned long size) {{
            (void)size;
            return allocate_work ? (void *)&reclaimed : NULL;
        }}
        static void sc2355_handle_pop_list(void *data) {{
            (void)data;
            if (!allocate_work) reclaimed++;
        }}
        {function}
        int main(void) {{
            allocate_work = 0;
            assert(sc2355_add_topop_list(7ULL) == 0);
            assert(reclaimed == 1);
            allocate_work = 1;
            assert(sc2355_add_topop_list(8ULL) == 0);
            assert(reclaimed == 1);
            return 0;
        }}
        """
        compile_and_run(self, self.base, "sdio_oom", program)

    def test_tx_classification_and_resched_positions(self) -> None:
        patcher.apply(self.source, self.state)
        tx = (self.source / "sc2355/tx.c").read_text("ascii")
        arp_pos = tx.index("AP ARP uses the flow-controlled data queue")
        arp_return = tx.index("return 1;", arp_pos)
        arp_guard = tx.index("SPRD_MODE_AP", arp_pos)
        self.assertLess(arp_pos, arp_guard)
        self.assertLess(arp_guard, arp_return)
        dns_pos = tx.index("ordinary AP DNS uses the data queue")
        dns_guard = tx.index("is_dns && !is_ipv4_dhcp", dns_pos)
        dns_exclude = tx.index("!is_vowifi2cmd && !is_alive_rtsp", dns_guard)
        dns_return = tx.index("return 1;", dns_exclude)
        self.assertLess(dns_exclude, dns_return)
        self.assertNotIn("tx_is_multicast_mac_addr(", tx[tx.index("static int tx_filter_ip_pkt(") :])
        poll = tx[tx.index("static void sc2355_poll_tx(") :]
        queue_pos = poll.index("tx_work_queue(tx_mgmt);")
        resched_pos = poll.index("cond_resched();")
        close_pos = poll.index("\t}", resched_pos)
        self.assertLess(queue_pos, resched_pos)
        self.assertLess(resched_pos, close_pos)
        self.assertEqual(poll.count("cond_resched();"), 1)


if __name__ == "__main__":
    unittest.main()

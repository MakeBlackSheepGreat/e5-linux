from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from unittest import mock
import sys

TOOLS = Path(__file__).resolve().parents[1]
if str(TOOLS) not in sys.path:
    sys.path.insert(0, str(TOOLS))

import luci_checklist
import luci_adapt
import luci_deploy
from luci_checklist import (
    TargetSnapshot,
    build_checklist,
    deep_contains,
    deep_union,
    markdown_checklist,
)
from luci_contract import (
    BLUETOOTH_SUBSTITUTION,
    EXPECTED_MU300_VIEW_JS_COUNT,
    EXPECTED_PAGE_COUNT,
    EXPECTED_PAGE_GROUPS,
    build_contract,
    contract_document,
    digest_bytes,
    find_e5_root,
)
from luci_deploy import apply_plan, build_plan, safe_destination
from luci_adapt import NV_SAFE_PAGE


class RuntimeContractTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.e5_root = find_e5_root()
        cls.contract = build_contract(cls.e5_root)

    def test_contract_has_exactly_22_pages_and_17_mu300_views(self) -> None:
        self.assertEqual(22, EXPECTED_PAGE_COUNT)
        self.assertEqual(17, EXPECTED_MU300_VIEW_JS_COUNT)
        self.assertEqual(EXPECTED_PAGE_COUNT, len(self.contract.pages))
        self.assertEqual(
            len(self.contract.pages),
            len({page.route for page in self.contract.pages}),
        )
        self.assertEqual(
            len(self.contract.pages),
            len({page.view for page in self.contract.pages}),
        )
        self.assertEqual(
            EXPECTED_MU300_VIEW_JS_COUNT,
            len(
                {
                    page.view
                    for page in self.contract.pages
                    if page.view.startswith("mu300/")
                }
            ),
        )
        self.assertEqual(
            {
                "e5-bluetooth": 1,
                "e5-infoscreen": 3,
                "mu300": 17,
                "unisoc-ota": 1,
            },
            EXPECTED_PAGE_GROUPS,
        )
        self.assertEqual(
            EXPECTED_PAGE_COUNT,
            sum(EXPECTED_PAGE_GROUPS.values()),
        )
        self.assertEqual(
            EXPECTED_PAGE_GROUPS,
            self.contract.summary()["page_groups"],
        )

    def test_contract_routes_match_effective_changxing60_staging(self) -> None:
        self.assertEqual(
            [
                "admin/home",
                "admin/modem/apn",
                "admin/modem/at",
                "admin/modem/battery",
                "admin/modem/cpu",
                "admin/modem/device",
                "admin/modem/esim",
                "admin/modem/forward",
                "admin/modem/locks",
                "admin/modem/nv",
                "admin/modem/settings",
                "admin/modem/sim",
                "admin/modem/sms",
                "admin/modem/sounds",
                "admin/modem/traffic",
                "admin/modem/ttl",
                "admin/services/e5-bluetooth",
                "admin/services/e5-infoscreen/navigation",
                "admin/services/e5-infoscreen/settings",
                "admin/services/e5-infoscreen/wallpapers",
                "admin/system/android",
                "admin/system/unisoc-ota",
            ],
            sorted(page.route for page in self.contract.pages),
        )

    def test_contract_includes_settings_once_and_excludes_non_pages(self) -> None:
        pages = {page.route: page for page in self.contract.pages}
        self.assertEqual(
            "e5-infoscreen/settings",
            pages["admin/services/e5-infoscreen/settings"].view,
        )
        self.assertEqual(
            "mu300/settings",
            pages["admin/modem/settings"].view,
        )
        self.assertIn("admin/system/unisoc-ota", pages)
        self.assertNotIn("admin/services/e5-sms", pages)
        self.assertNotIn("admin/status/overview", pages)
        self.assertNotIn("admin/modem", pages)
        self.assertNotIn("admin/services/e5-infoscreen", pages)
        self.assertFalse(
            any(page.view.startswith("e5-sms/") for page in self.contract.pages)
        )

    def test_contract_includes_ota_menu_acl_view_and_resources(self) -> None:
        ota = self.contract.page_by_route("admin/system/unisoc-ota")
        self.assertEqual("system/unisoc-ota", ota.view)
        self.assertEqual("usr/share/luci/menu.d/unisoc-ota.json", ota.menu_file)
        self.assertEqual(("luci-app-unisoc-ota",), ota.acl_roles)
        self.assertEqual(
            "www/luci-static/resources/view/system/unisoc-ota.js",
            ota.view_file.path,
        )
        self.assertEqual(
            "installer/runtime/luci-app-unisoc-ota/htdocs/"
            "luci-static/resources/view/system/unisoc-ota.js",
            ota.view_file.source,
        )
        ota_acl = next(
            acl
            for acl in self.contract.acls
            if "luci-app-unisoc-ota" in acl.roles
        )
        self.assertEqual(
            "installer/runtime/luci-app-unisoc-ota/root/"
            "usr/share/rpcd/acl.d/unisoc-ota.json",
            ota_acl.file.source,
        )
        grants = ota_acl.roles["luci-app-unisoc-ota"]
        self.assertIn("build_status", grants["read"]["ubus"]["unisoc-ota"])
        self.assertIn("generate", grants["write"]["ubus"]["unisoc-ota"])
        resources = {
            item.file.path[len("www/luci-static/resources/") :]: item
            for item in self.contract.resources
        }
        errors = resources["unisoc-ota/errors.js"]
        self.assertEqual(
            "installer/runtime/luci-app-unisoc-ota/htdocs/"
            "luci-static/resources/unisoc-ota/errors.js",
            errors.file.source,
        )
        self.assertIn("system/unisoc-ota", errors.required_by)
        self.assertIn(
            "system/unisoc-ota",
            resources["mu300/common.js"].required_by,
        )

    def test_contract_contains_required_missing_items(self) -> None:
        pages = {page.view for page in self.contract.pages}
        self.assertIn("mu300/boot", pages)
        self.assertIn("mu300/nv", pages)
        self.assertIn("mu300/sounds", pages)
        self.assertIn(
            "www/luci-static/resources/view/mu300/forward.css",
            {resource.file.path for resource in self.contract.resources},
        )
        self.assertIn(
            "admin/system/android",
            {page.route for page in self.contract.pages},
        )
        self.assertIn(
            "e5-cpu",
            {role for acl in self.contract.acls for role in acl.roles},
        )
        self.assertIn(
            "e5-nv",
            {role for acl in self.contract.acls for role in acl.roles},
        )
        self.assertIn(
            "e5-sounds",
            {role for acl in self.contract.acls for role in acl.roles},
        )

    def test_resource_scan_finds_boot_dependency_and_sms_css(self) -> None:
        resources = {
            item.file.path[len("www/luci-static/resources/") :]: item
            for item in self.contract.resources
        }
        self.assertIn(
            "mu300/boot", resources["mu300/boot-controls.js"].required_by
        )
        self.assertIn(
            "mu300/sms", resources["view/mu300/sms.css"].required_by
        )
        self.assertIn(
            "mu300/euicc", resources["mu300/vendor/jsQR.js"].required_by
        )

    def test_contract_includes_upstream_modemmanager_overlay_resources(self) -> None:
        resources = {
            item.file.path: item for item in self.contract.resources
        }
        helper = resources["www/luci-static/resources/modemmanager_helper.js"]
        self.assertEqual(
            "openwrt/overlay/www/luci-static/resources/modemmanager_helper.js",
            helper.file.source,
        )
        self.assertEqual(
            "e5da0149f7dd21b93fa1c7c3e0677066bfe2536d7f579a7fda21906ac19a2e6c",
            digest_bytes(helper.file.data),
        )
        status = resources[
            "www/luci-static/resources/view/modemmanager/status.js"
        ]
        self.assertEqual(
            "openwrt/overlay/www/luci-static/resources/view/modemmanager/status.js",
            status.file.source,
        )
        self.assertIn(b"e5-revision-rows", status.file.data)

    def test_contract_document_is_deterministic(self) -> None:
        first = contract_document(self.contract)
        second = contract_document(build_contract(self.e5_root))
        self.assertEqual(first, second)


class RecordedInventoryTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.root = find_e5_root().parent
        cls.inventory_path = (
            cls.root / "artifacts/logs/20261218-live-inventory.json"
        )
        cls.contract = build_contract(find_e5_root())
        cls.document = build_checklist(
            cls.contract,
            TargetSnapshot.from_inventory_file(cls.inventory_path),
        )

    def test_inventory_reports_specific_missing_pages(self) -> None:
        missing = {
            page["view"]
            for page in self.document["pages"]
            if page["status"] == "missing_view"
        }
        self.assertEqual(
            {"mu300/boot", "mu300/nv", "mu300/sounds"},
            missing,
        )

    def test_recorded_inventory_confirms_settings_and_ota_routes(self) -> None:
        inventory = json.loads(
            self.inventory_path.read_text(encoding="utf-8")
        )
        routes = {}
        for meta in inventory["menus"].values():
            routes.update(meta["data"])
        self.assertEqual(
            "view",
            routes["admin/services/e5-infoscreen/settings"]["action"]["type"],
        )
        self.assertEqual(
            "view",
            routes["admin/modem/settings"]["action"]["type"],
        )
        self.assertEqual(
            "view",
            routes["admin/system/unisoc-ota"]["action"]["type"],
        )
        self.assertNotIn("admin/services/e5-sms", routes)
        self.assertEqual("firstchild", routes["admin/modem"]["action"]["type"])
        self.assertNotEqual(
            "view",
            routes["admin/status/overview"]["action"]["type"],
        )

    def test_recorded_inventory_settings_is_exact_and_ota_is_divergent(self) -> None:
        pages = {page["route"]: page for page in self.document["pages"]}
        settings = pages["admin/services/e5-infoscreen/settings"]
        ota = pages["admin/system/unisoc-ota"]
        self.assertEqual("exact", settings["menu"]["status"])
        self.assertEqual("exact", settings["acl_status"])
        self.assertEqual("exact", ota["menu"]["status"])
        self.assertEqual("present_divergent", ota["status"])
        self.assertEqual("missing_grants", ota["acl_status"])

    def test_inventory_reports_missing_menus_and_acl_roles(self) -> None:
        missing_routes = {
            item["route"]
            for item in self.document["menus"]
            if item["status"] == "missing"
        }
        self.assertIn("admin/system/android", missing_routes)
        self.assertIn("admin/modem/nv", missing_routes)
        self.assertIn("admin/modem/sounds", missing_routes)

        missing_roles = {
            item["role"]
            for item in self.document["acls"]
            if item["status"] == "missing_role"
        }
        self.assertTrue({"e5-cpu", "e5-nv", "e5-sounds"} <= missing_roles)

    def test_inventory_recognizes_bluetooth_substitution(self) -> None:
        self.assertTrue(
            self.document["custom_preservation"][
                "bluetooth_substitution_detected"
            ]
        )
        bluetooth = next(
            page
            for page in self.document["pages"]
            if page["view"] == BLUETOOTH_SUBSTITUTION["contract_view"]
        )
        self.assertEqual("custom_substitution", bluetooth["status"])

    def test_inventory_route_diff_names_missing_extra_and_substitutions(self) -> None:
        diff = self.document["route_diff"]
        self.assertEqual(22, diff["baseline_route_count"])
        self.assertEqual(18, diff["matched_count"])
        self.assertEqual(
            [
                "admin/modem/nv",
                "admin/modem/sounds",
                "admin/services/e5-bluetooth",
                "admin/system/android",
            ],
            diff["missing"],
        )
        self.assertEqual(["admin/services/bluetooth"], diff["extra"])
        self.assertEqual(
            [
                "admin/modem/nv",
                "admin/modem/sounds",
                "admin/system/android",
            ],
            diff["effective_missing"],
        )
        by_name = {item["name"]: item for item in diff["substitutions"]}
        self.assertEqual("active", by_name["bluetooth"]["status"])
        self.assertEqual("not_installed", by_name["boot"]["status"])
        for route in (
            "admin/services/e5-infoscreen/settings",
            "admin/services/e5-infoscreen/navigation",
            "admin/services/e5-infoscreen/wallpapers",
        ):
            self.assertIn(route, diff["matched"])
        self.assertIn("## Route diff", markdown_checklist(self.document))

    def test_runtime_evidence_requires_readonly_nv_without_write_grant(self) -> None:
        evidence = {
            "acl": {"e5-nv": {"read": True, "write": True}},
        }
        document = build_checklist(
            self.contract,
            TargetSnapshot.from_inventory_file(self.inventory_path),
            evidence,
        )
        check = next(
            item
            for item in document["runtime_verification"]["checks"]
            if item["kind"] == "acl" and item["id"] == "e5-nv"
        )
        self.assertEqual("unverified_offline", check["status"])
        self.assertFalse(check["expected_write"])

    def test_runtime_checks_never_claim_offline_proof(self) -> None:
        runtime = self.document["runtime_verification"]
        self.assertTrue(runtime["runtime_only"])
        self.assertFalse(runtime["offline_can_prove"])
        self.assertGreater(runtime["pending"], 0)
        self.assertIn("Runtime-only proof", markdown_checklist(self.document))

    def test_runtime_evidence_marks_matching_checks(self) -> None:
        evidence = {
            "routes": {
                "admin/modem/nv": {"reachable": True, "rendered": True}
            },
            "acl": {"e5-nv": {"read": True, "write": False}},
            "ubus": {
                "e5-nv": {
                    "present": True,
                    "methods": ["status"],
                }
            },
        }
        document = build_checklist(
            self.contract,
            TargetSnapshot.from_inventory_file(self.inventory_path),
            evidence,
        )
        verified = {
            (item["kind"], item["id"])
            for item in document["runtime_verification"]["checks"]
            if item["status"] == "verified"
        }
        self.assertIn(("route", "admin/modem/nv"), verified)
        self.assertIn(("acl", "e5-nv"), verified)
        self.assertIn(("ubus", "e5-nv"), verified)


class SafeViewTests(unittest.TestCase):
    def test_safe_views_pass_node_syntax_and_behavior(self) -> None:
        node = shutil.which("node")
        if node is None:
            self.skipTest("node is not installed")
        source = luci_adapt.ASSET_ROOT / "mu300" / "nv-readonly.js"
        checked = subprocess.run(
            [node, "--check", str(source)],
            capture_output=True,
            text=True,
            timeout=30,
        )
        self.assertEqual(0, checked.returncode, checked.stderr or checked.stdout)
        completed = subprocess.run(
            [node, str(TOOLS / "tests" / "contract_safe_views.js")],
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=30,
        )
        self.assertEqual(0, completed.returncode, completed.stderr or completed.stdout)
        result = json.loads(completed.stdout.strip())
        self.assertEqual("ok", result["status"])

    def test_safe_views_declare_only_status_rpc(self) -> None:
        nv = NV_SAFE_PAGE.view_bytes.decode("utf-8")
        self.assertEqual(1, nv.count("rpc.declare"))
        self.assertIn("object: 'e5-nv'", nv)
        self.assertIn("method: 'status'", nv)
        self.assertIn("read_only !== true", nv)
        for forbidden in (
            "method: 'sync'",
            "method: 'backups'",
            "method: 'preview'",
            "method: 'manual_backup'",
            "method: 'prepare_download'",
            "cgi-bin",
        ):
            self.assertNotIn(forbidden, nv)
        role = NV_SAFE_PAGE.acl_document[NV_SAFE_PAGE.role]
        self.assertEqual(
            ["status"],
            role["read"]["ubus"][NV_SAFE_PAGE.object_name],
        )
        self.assertEqual({}, role["write"])


class MergeTests(unittest.TestCase):
    def test_deep_contains_ignores_list_order(self) -> None:
        self.assertTrue(
            deep_contains(
                {"read": {"ubus": {"e5-cpu": ["reset", "get", "apply"]}}},
                {"read": {"ubus": {"e5-cpu": ["get", "apply"]}}},
            )
        )

    def test_deep_union_retains_custom_acl_values(self) -> None:
        existing = {
            "read": {"ubus": {"custom": ["read"]}, "uci": ["custom"]},
            "description": "local text",
        }
        required = {
            "read": {"ubus": {"custom": ["extra"]}, "uci": ["required"]},
            "write": {"ubus": {"custom": ["set"]}},
        }
        result = deep_union(existing, required)
        self.assertEqual("local text", result["description"])
        self.assertEqual(["read", "extra"], result["read"]["ubus"]["custom"])
        self.assertEqual(["custom", "required"], result["read"]["uci"])
        self.assertEqual(["set"], result["write"]["ubus"]["custom"])


class DeploymentTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.contract = build_contract(find_e5_root())

    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory(
            dir=Path(__file__).resolve().parent
        )
        self.root = Path(self.temp.name) / "offline-root"
        self.root.mkdir()
        (self.root / "etc").mkdir()
        (self.root / "etc/openwrt_release").write_text(
            "DISTRIB_ID='OpenWrt'\n", encoding="utf-8"
        )

    def tearDown(self) -> None:
        self.temp.cleanup()

    def put(self, relative: str, data: bytes) -> Path:
        path = self.root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        return path

    def tree_digest(self) -> dict[str, bytes]:
        return {
            path.relative_to(self.root).as_posix(): path.read_bytes()
            for path in self.root.rglob("*")
            if path.is_file()
        }

    def test_plan_has_zero_writes(self) -> None:
        self.put(
            "www/luci-static/resources/view/mu300/home.js",
            b"custom home\n",
        )
        before = self.tree_digest()
        result = luci_deploy.plan_document(self.contract, self.root)
        self.assertFalse(result["apply"])
        self.assertGreater(result["changes"], 0)
        self.assertEqual(before, self.tree_digest())

    def test_apply_preserves_custom_and_idempotent(self) -> None:
        custom_home = self.put(
            "www/luci-static/resources/view/mu300/home.js",
            b"custom home\n",
        )
        custom_module = self.put(
            "www/luci-static/resources/mu300/buttons.js",
            b"custom buttons\n",
        )
        actions = build_plan(self.contract, self.root)
        result = apply_plan(
            self.root, actions, require_marker=True
        )
        self.assertTrue(result["applied"])
        self.assertEqual(b"custom home\n", custom_home.read_bytes())
        self.assertEqual(b"custom buttons\n", custom_module.read_bytes())
        self.assertFalse(
            (
                self.root
                / "www/luci-static/resources/view/mu300/boot.js"
            ).is_file()
        )
        boot_controls = {
            item.file.path: item for item in self.contract.resources
        }["www/luci-static/resources/mu300/boot-controls.js"]
        self.assertEqual(
            boot_controls.file.data,
            (
                self.root
                / "www/luci-static/resources/mu300/boot-controls.js"
            ).read_bytes(),
        )
        self.assertEqual(
            NV_SAFE_PAGE.view_bytes,
            (
                self.root
                / "www/luci-static/resources/view/mu300/nv.js"
            ).read_bytes(),
        )
        sounds_page = self.contract.page_by_route("admin/modem/sounds")
        self.assertEqual(
            sounds_page.view_file.data,
            (
                self.root
                / "www/luci-static/resources/view/mu300/sounds.js"
            ).read_bytes(),
        )
        nv_acl = json.loads(
            (
                self.root / "usr/share/rpcd/acl.d/e5-nv.json"
            ).read_text(encoding="utf-8")
        )
        self.assertEqual(
            NV_SAFE_PAGE.acl_document[NV_SAFE_PAGE.role],
            nv_acl[NV_SAFE_PAGE.role],
        )
        self.assertEqual({}, nv_acl[NV_SAFE_PAGE.role]["write"])
        sounds_acl = json.loads(
            (
                self.root / "usr/share/rpcd/acl.d/e5-sounds.json"
            ).read_text(encoding="utf-8")
        )
        expected_sounds_acl = next(
            acl.roles["e5-sounds"]
            for acl in self.contract.acls
            if "e5-sounds" in acl.roles
        )
        self.assertTrue(
            deep_contains(sounds_acl["e5-sounds"], expected_sounds_acl)
        )
        self.assertIn(
            "configure",
            sounds_acl["e5-sounds"]["write"]["ubus"]["e5-sounds"],
        )
        self.assertTrue(
            (
                self.root
                / "www/luci-static/resources/view/mu300/forward.css"
            ).is_file()
        )
        self.assertTrue(
            (
                self.root
                / "www/luci-static/resources/view/system/unisoc-ota.js"
            ).is_file()
        )
        self.assertTrue(
            (
                self.root
                / "www/luci-static/resources/unisoc-ota/errors.js"
            ).is_file()
        )
        ota_menu = json.loads(
            (
                self.root
                / "usr/share/luci/menu.d/unisoc-ota.json"
            ).read_text(encoding="utf-8")
        )
        self.assertIn("admin/system/unisoc-ota", ota_menu)
        mu300_menu = json.loads(
            (
                self.root
                / "usr/share/luci/menu.d/luci-app-mu300.json"
            ).read_text(encoding="utf-8")
        )
        self.assertNotIn("admin/system/android", mu300_menu)
        second = apply_plan(
            self.root,
            build_plan(self.contract, self.root),
            require_marker=True,
        )
        self.assertTrue(second["applied"])
        self.assertEqual(0, second["changes"])

    def test_menu_merge_retains_foreign_route(self) -> None:
        self.put(
            "usr/share/luci/menu.d/luci-app-mu300.json",
            json.dumps(
                {
                    "admin/modem/custom": {
                        "title": "Custom",
                        "action": {"type": "view", "path": "custom/page"},
                    }
                }
            ).encode("utf-8"),
        )
        actions = build_plan(self.contract, self.root)
        result = apply_plan(self.root, actions, require_marker=True)
        self.assertTrue(result["applied"])
        menu = json.loads(
            (
                self.root
                / "usr/share/luci/menu.d/luci-app-mu300.json"
            ).read_text(encoding="utf-8")
        )
        self.assertIn("admin/modem/custom", menu)
        self.assertIn("admin/modem/ttl", menu)
        self.assertNotIn("admin/system/android", menu)

    def test_plan_includes_ota_menu_acl_view_and_error_resource(self) -> None:
        actions = {
            action.path: action
            for action in build_plan(self.contract, self.root)
        }
        menu = actions["usr/share/luci/menu.d/unisoc-ota.json"]
        self.assertEqual("create", menu.action)
        menu_data = json.loads(menu.data)
        self.assertEqual(
            "view",
            menu_data["admin/system/unisoc-ota"]["action"]["type"],
        )
        acl = actions["usr/share/rpcd/acl.d/unisoc-ota.json"]
        self.assertEqual("create", acl.action)
        self.assertIn("luci-app-unisoc-ota", json.loads(acl.data))
        self.assertEqual(
            "create",
            actions[
                "www/luci-static/resources/view/system/unisoc-ota.js"
            ].action,
        )
        self.assertEqual(
            "create",
            actions[
                "www/luci-static/resources/unisoc-ota/errors.js"
            ].action,
        )

    def test_acl_merge_retains_custom_role_and_grant(self) -> None:
        self.put(
            "usr/share/rpcd/acl.d/luci-app-mu300.json",
            json.dumps(
                {
                    "luci-app-mu300": {
                        "read": {"ubus": {"custom": ["get"]}},
                        "write": {},
                    },
                    "custom-role": {"read": {}},
                }
            ).encode("utf-8"),
        )
        actions = build_plan(self.contract, self.root)
        result = apply_plan(self.root, actions, require_marker=True)
        self.assertTrue(result["applied"])
        acl = json.loads(
            (
                self.root
                / "usr/share/rpcd/acl.d/luci-app-mu300.json"
            ).read_text(encoding="utf-8")
        )
        self.assertIn("custom-role", acl)
        self.assertIn(
            "get", acl["luci-app-mu300"]["read"]["ubus"]["custom"]
        )
        self.assertIn("e5status", acl["luci-app-mu300"]["read"]["ubus"])

    def test_bluetooth_substitution_skips_duplicate_files(self) -> None:
        self.put(
            "usr/share/luci/menu.d/luci-app-unisoc-bluetooth.json",
            json.dumps(
                {
                    "admin/services/bluetooth": {
                        "title": "Bluetooth",
                        "action": {
                            "type": "view",
                            "path": "unisoc-bluetooth/settings",
                        },
                        "depends": {
                            "acl": ["luci-app-unisoc-bluetooth"]
                        },
                    }
                }
            ).encode("utf-8"),
        )
        self.put(
            "usr/share/rpcd/acl.d/unisoc-bluetooth.json",
            json.dumps(
                {"luci-app-unisoc-bluetooth": {"read": {}, "write": {}}}
            ).encode("utf-8"),
        )
        self.put(
            "www/luci-static/resources/view/unisoc-bluetooth/settings.js",
            b"vendor bluetooth settings\n",
        )
        actions = build_plan(self.contract, self.root)
        skipped = {
            action.path for action in actions if action.action == "skip"
        }
        self.assertIn(
            "usr/share/luci/menu.d/luci-app-e5-bluetooth.json", skipped
        )
        self.assertIn(
            "usr/share/rpcd/acl.d/luci-app-e5-bluetooth.json", skipped
        )
        self.assertIn(
            "www/luci-static/resources/view/e5-bluetooth/settings.js",
            skipped,
        )

    def test_plan_creates_safe_nv_public_sounds_and_skips_unsafe_boot(self) -> None:
        actions = {action.path: action for action in build_plan(self.contract, self.root)}
        self.assertEqual("create", actions[NV_SAFE_PAGE.view_target].action)
        self.assertEqual(NV_SAFE_PAGE.view_bytes, actions[NV_SAFE_PAGE.view_target].data)
        sounds_page = self.contract.page_by_route("admin/modem/sounds")
        self.assertEqual("create", actions[sounds_page.view_file.path].action)
        self.assertEqual(
            sounds_page.view_file.data,
            actions[sounds_page.view_file.path].data,
        )
        self.assertEqual("skip", actions["www/luci-static/resources/view/mu300/boot.js"].action)
        boot_controls = {
            item.file.path: item for item in self.contract.resources
        }["www/luci-static/resources/mu300/boot-controls.js"]
        self.assertEqual(
            "create",
            actions["www/luci-static/resources/mu300/boot-controls.js"].action,
        )
        self.assertEqual(
            boot_controls.file.data,
            actions["www/luci-static/resources/mu300/boot-controls.js"].data,
        )
        nv_acl = actions[NV_SAFE_PAGE.acl_target]
        self.assertEqual("create", nv_acl.action)
        nv_document = json.loads(nv_acl.data)
        self.assertEqual(
            NV_SAFE_PAGE.acl_document[NV_SAFE_PAGE.role],
            nv_document[NV_SAFE_PAGE.role],
        )
        sounds_acl = actions["usr/share/rpcd/acl.d/e5-sounds.json"]
        self.assertEqual("create", sounds_acl.action)
        sounds_document = json.loads(sounds_acl.data)
        self.assertIn(
            "configure",
            sounds_document["e5-sounds"]["write"]["ubus"]["e5-sounds"],
        )
        plan = luci_deploy.plan_document(self.contract, self.root)
        self.assertEqual(
            "admin/system/android",
            plan["excluded_routes"][0]["route"],
        )

    def test_known_upstream_nv_is_replaced_and_public_sounds_is_preserved(self) -> None:
        nv_page = self.contract.page_by_route("admin/modem/nv")
        sounds_page = self.contract.page_by_route("admin/modem/sounds")
        nv_view = self.put(nv_page.view_file.path, nv_page.view_file.data)
        sounds_view = self.put(
            sounds_page.view_file.path, sounds_page.view_file.data
        )
        acl_files = {
            acl.file.path: acl.file.data for acl in self.contract.acls
        }
        nv_acl = self.put(
            NV_SAFE_PAGE.acl_target, acl_files[NV_SAFE_PAGE.acl_target]
        )
        sounds_acl = self.put(
            "usr/share/rpcd/acl.d/e5-sounds.json",
            acl_files["usr/share/rpcd/acl.d/e5-sounds.json"],
        )
        actions = {action.path: action for action in build_plan(self.contract, self.root)}
        self.assertEqual("replace", actions[nv_page.view_file.path].action)
        self.assertEqual("replace_acl", actions[NV_SAFE_PAGE.acl_target].action)
        self.assertNotIn(sounds_page.view_file.path, actions)
        self.assertNotIn("usr/share/rpcd/acl.d/e5-sounds.json", actions)
        result = apply_plan(
            self.root, list(actions.values()), require_marker=True
        )
        self.assertTrue(result["applied"])
        self.assertEqual(NV_SAFE_PAGE.view_bytes, nv_view.read_bytes())
        self.assertEqual(sounds_page.view_file.data, sounds_view.read_bytes())
        nv_document = json.loads(nv_acl.read_text(encoding="utf-8"))
        self.assertEqual({}, nv_document[NV_SAFE_PAGE.role]["write"])
        self.assertEqual(
            ["status"],
            nv_document[NV_SAFE_PAGE.role]["read"]["ubus"][
                NV_SAFE_PAGE.object_name
            ],
        )
        public_sounds = json.loads(sounds_acl.read_text(encoding="utf-8"))
        self.assertIn(
            "configure",
            public_sounds["e5-sounds"]["write"]["ubus"]["e5-sounds"],
        )

    def test_retired_nx_sounds_stub_is_replaced_and_acl_is_upgraded(self) -> None:
        sounds_page = self.contract.page_by_route("admin/modem/sounds")
        retired = b"retired NX sounds compatibility stub\n"
        self.put(sounds_page.view_file.path, retired)
        self.put(
            "usr/share/rpcd/acl.d/e5-sounds.json",
            json.dumps(
                {
                    "e5-sounds": {
                        "read": {"ubus": {"e5-sounds": ["status"]}},
                        "write": {},
                    }
                }
            ).encode("utf-8"),
        )
        with mock.patch.dict(
            luci_deploy.RETIRED_NX_VIEW_HASHES,
            {
                sounds_page.view_file.path: frozenset(
                    {digest_bytes(retired)}
                )
            },
            clear=False,
        ):
            actions = {
                action.path: action
                for action in build_plan(self.contract, self.root)
            }
        self.assertEqual("replace", actions[sounds_page.view_file.path].action)
        self.assertEqual(
            sounds_page.view_file.data,
            actions[sounds_page.view_file.path].data,
        )
        self.assertEqual(
            "merge_acl",
            actions["usr/share/rpcd/acl.d/e5-sounds.json"].action,
        )
        result = apply_plan(
            self.root,
            list(actions.values()),
            require_marker=True,
        )
        self.assertTrue(result["applied"])
        self.assertEqual(
            sounds_page.view_file.data,
            (self.root / sounds_page.view_file.path).read_bytes(),
        )
        acl = json.loads(
            (
                self.root / "usr/share/rpcd/acl.d/e5-sounds.json"
            ).read_text(encoding="utf-8")
        )
        self.assertIn(
            "configure",
            acl["e5-sounds"]["write"]["ubus"]["e5-sounds"],
        )

    def test_divergent_safe_page_view_blocks_apply_without_writes(self) -> None:
        custom = self.put(NV_SAFE_PAGE.view_target, b"custom nv view\n")
        actions = build_plan(self.contract, self.root)
        blocked = [action for action in actions if action.action == "block"]
        self.assertEqual([NV_SAFE_PAGE.view_target], [item.path for item in blocked])
        result = apply_plan(self.root, actions, require_marker=True)
        self.assertFalse(result["applied"])
        self.assertEqual(b"custom nv view\n", custom.read_bytes())
        sounds_page = self.contract.page_by_route("admin/modem/sounds")
        self.assertFalse((self.root / sounds_page.view_file.path).exists())

    def test_safe_adaptations_are_recognized_after_apply(self) -> None:
        apply_plan(
            self.root,
            build_plan(self.contract, self.root),
            require_marker=True,
        )
        document = build_checklist(
            self.contract, TargetSnapshot(root=self.root)
        )
        pages = {page["route"]: page for page in document["pages"]}
        nv = pages["admin/modem/nv"]
        sounds = pages["admin/modem/sounds"]
        self.assertEqual("safe_read_only", nv["status"])
        self.assertEqual("read_only", nv["acl_status"])
        self.assertEqual("exact", sounds["status"])
        self.assertEqual("exact", sounds["acl_status"])
        sounds_acl_check = next(
            check
            for check in document["runtime_verification"]["checks"]
            if check["kind"] == "acl" and check["id"] == "e5-sounds"
        )
        self.assertTrue(sounds_acl_check["expected_write"])
        for route in (
            "admin/services/e5-infoscreen/settings",
            "admin/services/e5-infoscreen/navigation",
            "admin/services/e5-infoscreen/wallpapers",
        ):
            self.assertIn(route, document["route_diff"]["matched"])
            self.assertTrue((self.root / pages[route]["view_file"]["path"]).is_file())
        self.assertNotIn(
            "www/luci-static/resources/view/mu300/boot.js",
            {
                path.relative_to(self.root).as_posix()
                for path in self.root.rglob("*")
                if path.is_file()
            },
        )

    def test_boot_substitution_is_detected_and_reported(self) -> None:
        self.put(
            "usr/share/luci/menu.d/luci-app-nxboot.json",
            json.dumps(
                {
                    "admin/system/nxboot": {
                        "title": "启动切换",
                        "order": 86,
                        "action": {"type": "view", "path": "nxboot/switch"},
                        "depends": {"acl": ["luci-app-nxboot"]},
                    }
                }
            ).encode("utf-8"),
        )
        self.put(
            "usr/share/rpcd/acl.d/luci-app-nxboot.json",
            json.dumps(
                {
                    "luci-app-nxboot": {
                        "read": {"ubus": {"nxboot": ["status"]}},
                        "write": {"ubus": {"nxboot": ["act"]}},
                    }
                }
            ).encode("utf-8"),
        )
        self.put(
            "www/luci-static/resources/view/nxboot/switch.js",
            b"nxboot view\n",
        )
        actions = {action.path: action for action in build_plan(self.contract, self.root)}
        self.assertIn(
            "nxboot substitution is active",
            actions["www/luci-static/resources/view/mu300/boot.js"].reason,
        )
        document = build_checklist(
            self.contract, TargetSnapshot(root=self.root)
        )
        boot = next(
            page
            for page in document["pages"]
            if page["route"] == "admin/system/android"
        )
        self.assertEqual("custom_substitution", boot["status"])
        by_name = {
            item["name"]: item for item in document["route_diff"]["substitutions"]
        }
        self.assertEqual("active", by_name["boot"]["status"])
        self.assertIn("admin/system/nxboot", document["route_diff"]["extra"])
        self.assertNotIn(
            "admin/system/android",
            document["route_diff"]["effective_missing"],
        )

    def test_safe_destination_rejects_escape(self) -> None:
        with self.assertRaises(ValueError):
            safe_destination(self.root, "../../outside")
        with self.assertRaises(ValueError):
            safe_destination(self.root, str(Path(self.root).anchor))

    def test_upstream_modemmanager_resources_replace_known_package_files(self) -> None:
        helper_path = "www/luci-static/resources/modemmanager_helper.js"
        old_helper = b"'use strict';old package helper\n"
        self.put(helper_path, old_helper)
        self.put(
            "www/luci-static/resources/protocol/modemmanager.js",
            b"o.value('custom','custom');\n",
        )
        known = {
            **luci_deploy.UPGRADABLE_UPSTREAM_RESOURCE_HASHES,
            helper_path: frozenset({digest_bytes(old_helper)}),
        }
        with mock.patch.object(
            luci_deploy,
            "UPGRADABLE_UPSTREAM_RESOURCE_HASHES",
            known,
        ):
            actions = {
                action.path: action
                for action in build_plan(self.contract, self.root)
            }
            self.assertEqual("replace", actions[helper_path].action)
            self.assertIn(
                b"getModemSims",
                actions[helper_path].data,
            )
            protocol = actions[
                "www/luci-static/resources/protocol/modemmanager.js"
            ]
            self.assertEqual("replace", protocol.action)
            self.assertIn(b"o.value('keep'", protocol.data)
            result = apply_plan(
                self.root,
                list(actions.values()),
                require_marker=True,
            )
            self.assertTrue(result["applied"], result)
        self.assertEqual(
            (self.root / helper_path).read_bytes(),
            {
                item.file.path: item for item in self.contract.resources
            }[helper_path].file.data,
        )
        self.assertIn(
            b"Keep existing initial EPS bearer",
            (
                self.root
                / "www/luci-static/resources/protocol/modemmanager.js"
            ).read_bytes(),
        )

    def test_root_marker_is_required_for_explicit_apply(self) -> None:
        (self.root / "etc/openwrt_release").unlink()
        with self.assertRaises(ValueError):
            apply_plan(
                self.root,
                build_plan(self.contract, self.root),
                require_marker=True,
            )

    def test_rollback_restores_earlier_write(self) -> None:
        custom_home = self.put(
            "www/luci-static/resources/view/mu300/home.js",
            b"custom home\n",
        )
        actions = [
            action
            for action in build_plan(self.contract, self.root)
            if action.action != "skip"
        ]
        original = luci_deploy._atomic_write
        calls = {"count": 0}

        def fail_second(destination: Path, data: bytes, mode: int) -> None:
            calls["count"] += 1
            if calls["count"] == 2:
                raise OSError("simulated write failure")
            original(destination, data, mode)

        result = apply_plan(
            self.root,
            actions,
            require_marker=True,
            writer=fail_second,
        )
        self.assertFalse(result["applied"])
        self.assertEqual(b"custom home\n", custom_home.read_bytes())
        created = [
            action.path
            for action in actions[:2]
            if action.path
            != "www/luci-static/resources/view/mu300/home.js"
        ]
        for relative in created:
            self.assertFalse((self.root / relative).exists())


if __name__ == "__main__":
    unittest.main()

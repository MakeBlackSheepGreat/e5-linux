#!/usr/bin/env python3
"""CLI for offline LuCI contract inspection and deployment planning."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys
from typing import Any

from luci_checklist import TargetSnapshot, build_checklist, markdown_checklist
from luci_contract import EXPECTED_PAGE_COUNT, build_contract, contract_document
from luci_deploy import apply_plan, build_plan, plan_document, validate_offline_root


def _load_json(path: Path | None) -> dict[str, Any] | None:
    if path is None:
        return None
    value = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(value, dict):
        raise ValueError(f"{path} must contain a JSON object")
    return value


def _print_json(value: Any) -> None:
    json.dump(value, sys.stdout, ensure_ascii=False, indent=2)
    sys.stdout.write("\n")


def command_contract(args: argparse.Namespace) -> int:
    contract = build_contract(args.e5_root)
    _print_json(contract_document(contract))
    return 0


def command_checklist(args: argparse.Namespace) -> int:
    contract = build_contract(args.e5_root)
    if args.target and args.inventory:
        raise ValueError("Use --target or --inventory, not both")
    if args.target:
        snapshot = TargetSnapshot(root=args.target)
    elif args.inventory:
        snapshot = TargetSnapshot.from_inventory_file(args.inventory)
    else:
        raise ValueError("checklist requires --target or --inventory")
    evidence = _load_json(args.runtime_evidence)
    document = build_checklist(contract, snapshot, evidence)
    if args.format == "markdown":
        sys.stdout.write(markdown_checklist(document))
    else:
        _print_json(document)
    return 0 if document["offline"]["ready"] else 1


def command_deploy(args: argparse.Namespace) -> int:
    if not args.target:
        raise ValueError("deploy requires --target")
    root = validate_offline_root(args.target, require_marker=True)
    contract = build_contract(args.e5_root)
    if not args.apply:
        _print_json(plan_document(contract, root))
        return 0
    actions = build_plan(contract, root)
    result = apply_plan(root, actions, require_marker=True)
    _print_json(result)
    return 0 if result.get("applied") else 1


def parser() -> argparse.ArgumentParser:
    result = argparse.ArgumentParser(description=__doc__)
    result.add_argument(
        "--e5-root",
        type=Path,
        default=None,
        help="e5-linux source root; auto-detected by default",
    )
    subparsers = result.add_subparsers(dest="command", required=True)

    contract_parser = subparsers.add_parser(
        "contract",
        help=f"print the derived {EXPECTED_PAGE_COUNT}-page source contract",
    )
    contract_parser.set_defaults(handler=command_contract)

    checklist_parser = subparsers.add_parser(
        "checklist", help="inspect an offline root or recorded inventory"
    )
    source = checklist_parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--target", type=Path)
    source.add_argument("--inventory", type=Path)
    checklist_parser.add_argument(
        "--runtime-evidence",
        type=Path,
        help="optional authenticated runtime evidence JSON",
    )
    checklist_parser.add_argument(
        "--format",
        choices=("json", "markdown"),
        default="json",
    )
    checklist_parser.set_defaults(handler=command_checklist)

    deploy_parser = subparsers.add_parser(
        "deploy", help="plan by default; write only with explicit --apply"
    )
    deploy_parser.add_argument("--target", type=Path, required=True)
    deploy_parser.add_argument(
        "--apply",
        action="store_true",
        help="apply missing files and JSON unions to the offline root",
    )
    deploy_parser.set_defaults(handler=command_deploy)
    return result


def main(argv: list[str] | None = None) -> int:
    args = parser().parse_args(argv)
    try:
        return int(args.handler(args))
    except (OSError, ValueError, KeyError) as error:
        sys.stderr.write(f"error: {error}\n")
        return 2


if __name__ == "__main__":
    raise SystemExit(main())


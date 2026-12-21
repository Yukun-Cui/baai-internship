#!/usr/bin/env python3
"""
Validator for FlagGems operator implementation completeness.

Checks that a generated operator has:
- operators.yaml entries with KernelGen label
- test file with pytest marks
- benchmark file with pytest marks
"""

import argparse
import logging
import os
import re
import sys
from collections import defaultdict
from typing import Any

from backward_support import (
    registrations,
    resolve_backward_contract,
    validate_autograd_contract,
)

try:
    import yaml
except ImportError:
    yaml = None

logger = logging.getLogger(__name__)


def infer_aten_ops_from_worktree(worktree_path: str, operator: str) -> list[str]:
    """
    Infer registered ATen ops by parsing src/flag_gems/__init__.py.

    Fallback when aten_ops_registered is missing from CC output.

    Returns:
        List of aten ops like ['sign', 'sign.out', 'sign_']
    """
    wrappers = {operator, f"{operator}_", f"{operator}_out"}
    aten_names = {operator, f"{operator}_"}
    return [
        name
        for name, wrapper in registrations(worktree_path).items()
        if name.split(".", 1)[0] in aten_names or wrapper in wrappers
    ]


def read_operator_entries(worktree_path: str) -> dict[str, dict]:
    if yaml is None:
        raise ValueError("pyyaml not installed")

    yaml_path = os.path.join(worktree_path, "conf", "operators.yaml")
    try:
        with open(yaml_path) as f:
            data = yaml.load(f, Loader=getattr(yaml, "CSafeLoader", yaml.SafeLoader))
    except FileNotFoundError as e:
        raise ValueError("conf/operators.yaml not found") from e
    except (OSError, UnicodeError, yaml.YAMLError) as e:
        raise ValueError(f"Failed to read conf/operators.yaml: {e}") from e

    entries = data.get("ops") if isinstance(data, dict) else None
    if not isinstance(entries, list) or any(
        not isinstance(entry, dict) or not isinstance(entry.get("id"), str)
        for entry in entries
    ):
        raise ValueError(
            "conf/operators.yaml must contain an 'ops' list of entries with IDs"
        )
    return {entry["id"]: entry for entry in entries}


def resolve_operator_ids(
    operator: str,
    aten_ops: list[str],
    entries: dict[str, dict],
    wrappers: dict[str, str],
) -> tuple[list[str], list[str]]:
    """Resolve each ATen registration to an operator ID using YAML's `for` lists."""
    ids_by_aten = defaultdict(set)
    for op_id, entry in entries.items():
        names = entry.get("for")
        if not isinstance(names, list):
            continue
        for name in names:
            if isinstance(name, str) and ("_backward" not in op_id or "backward" in name):
                # Autograd backward entries also reference their forward ATen names.
                ids_by_aten[name].add(op_id)

    operator_ids = []
    missing = []
    for name in dict.fromkeys(aten_ops):
        candidates = ids_by_aten.get(name, set())
        if len(candidates) == 1:
            operator_ids.append(next(iter(candidates)))
        elif candidates:
            # Multiple entries may reference an overload, such as an alias or a
            # specialization. Prefer IDs associated with this registration or task.
            dispatch_id = name.replace(".", "_")
            wrapper = wrappers.get(name, "")
            base = name.split(".", 1)[0]
            preferred = [dispatch_id, wrapper, operator, base]
            preferred += [op_id.lstrip("_") for op_id in preferred]
            op_id = next((op_id for op_id in preferred if op_id in candidates), None)
            if op_id is None:
                missing.append(
                    f"operators.yaml: multiple IDs reference ATen op {name!r} in 'for': "
                    + ", ".join(sorted(candidates))
                )
            else:
                operator_ids.append(op_id)
        else:
            missing.append(f"operators.yaml: no 'for' entry references ATen op {name!r}")
    return list(dict.fromkeys(operator_ids)), missing


def check_pytest_marks(file_path: str, operator_ids: list[str]) -> dict[str, Any]:
    """
    Check if test/benchmark file has pytest.mark decorators for all variants.

    Returns:
        {
            "valid": bool,
            "missing": list[str],
            "found": list[str]
        }
    """
    if not os.path.exists(file_path):
        return {
            "valid": False,
            "missing": [f"{file_path} not found"],
            "found": [],
        }

    try:
        with open(file_path) as f:
            content = f.read()
    except Exception as e:
        return {
            "valid": False,
            "missing": [f"Failed to read {file_path}: {e}"],
            "found": [],
        }

    missing = []
    found = []

    for op_id in operator_ids:
        # Look for @pytest.mark.<op_id>
        mark_pattern = rf"@pytest\.mark\.{re.escape(op_id)}\b"
        if not re.search(mark_pattern, content):
            missing.append(f"{file_path}: missing @pytest.mark.{op_id}")
        else:
            found.append(op_id)

    return {"valid": len(missing) == 0, "missing": missing, "found": found}


def validate_operator(
    worktree_path: str, operator: str, aten_ops: list[str]
) -> dict[str, Any]:
    """
    Validate operator implementation completeness.

    Args:
        worktree_path: Path to worktree
        operator: Base operator name (e.g., 'sign')
        aten_ops: Registered ATen ops (e.g., ['sign', 'sign.out', 'sign_'])
                  If empty, will attempt to infer from worktree

    Returns:
        {
            "valid": bool,
            "missing": list[str],  # All missing items
            "checks": {
                "operators_yaml": {...},
                "test_file": {...},
                "benchmark_file": {...}
            }
        }
    """
    try:
        entries = read_operator_entries(worktree_path)
    except ValueError as e:
        missing = [str(e)]
        return {
            "valid": False,
            "missing": missing,
            "checks": {"operators_yaml": {"valid": False, "missing": missing, "found": []}},
        }

    contract = resolve_backward_contract(worktree_path, operator)
    if not contract.autograd and not aten_ops:
        logger.debug(
            f"aten_ops_registered missing or empty, inferring from worktree for {operator}"
        )
        aten_ops = infer_aten_ops_from_worktree(worktree_path, operator)
        if not aten_ops:
            logger.warning(
                f"Cannot infer aten_ops for {operator}, validation will be incomplete"
            )
            return {
                "valid": False,
                "missing": [
                    f"Cannot determine registered ATen ops for {operator} "
                    f"(aten_ops_registered missing from CC output and inference failed)"
                ],
                "checks": {},
            }

    if contract.autograd:
        operator_ids = [operator.lstrip("_")]
        yaml_missing = []
    else:
        operator_ids, yaml_missing = resolve_operator_ids(
            operator, aten_ops, entries, registrations(worktree_path)
        )
    logger.debug(f"Resolved operator IDs for {operator}: {operator_ids}")

    found = []
    for op_id in operator_ids:
        if op_id not in entries:
            yaml_missing.append(f"operators.yaml: {op_id} not found")
        elif "KernelGen" not in (entries[op_id].get("labels") or []):
            yaml_missing.append(f"operators.yaml: {op_id} missing 'KernelGen' label")
        else:
            found.append(op_id)
    checks = {
        "operators_yaml": {
            "valid": not yaml_missing,
            "missing": yaml_missing,
            "found": found,
        },
        "test_file": check_pytest_marks(
            os.path.join(worktree_path, contract.test_file), operator_ids
        ),
        "benchmark_file": check_pytest_marks(
            os.path.join(worktree_path, contract.benchmark_file), operator_ids
        ),
    }
    missing = [item for check in checks.values() for item in check["missing"]]
    if contract.autograd:
        op_id = operator_ids[0]
        missing.extend(validate_autograd_contract(worktree_path, contract, op_id))
        forward_names = entries.get(op_id, {}).get("for") or []
        registered = infer_aten_ops_from_worktree(worktree_path, contract.forward_name)
        if not forward_names or not set(forward_names).issubset(registered):
            missing.append(
                "autograd backward YAML 'for' must reference the registered forward ATen operator"
            )
        return {
            "valid": not missing,
            "missing": missing,
            "checks": checks,
            "backward_mode": contract.mode,
        }
    return {"valid": not missing, "missing": missing, "checks": checks}


def main():
    """CLI entry point."""
    parser = argparse.ArgumentParser(
        description="Validate FlagGems operator implementation completeness"
    )
    parser.add_argument("worktree_path", help="Path to worktree")
    parser.add_argument("operator", help="Base operator name (e.g., 'sign')")
    parser.add_argument(
        "aten_ops",
        nargs="*",
        help="Registered ATen ops (e.g., sign sign.out sign_). "
        "If omitted, will attempt to infer from worktree.",
    )
    parser.add_argument(
        "-v", "--verbose", action="store_true", help="Enable debug logging"
    )

    args = parser.parse_args()

    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(levelname)s: %(message)s",
    )

    if yaml is None:
        logger.error("pyyaml is required. Install it with: pip install pyyaml")
        sys.exit(1)

    result = validate_operator(args.worktree_path, args.operator, args.aten_ops)

    if result["valid"]:
        logger.info(f"✅ Operator '{args.operator}' validation PASSED")
        sys.exit(0)
    else:
        logger.error(f"❌ Operator '{args.operator}' validation FAILED")
        logger.error(f"Missing items ({len(result['missing'])}):")
        for item in result["missing"]:
            logger.error(f"  - {item}")
        sys.exit(1)


if __name__ == "__main__":
    main()

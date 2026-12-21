#!/usr/bin/env python3
"""
Sort registrations in FlagGems codebase to maintain alphabetical order.

This script automatically sorts:
1. operators.yaml entries by operator id
2. ops/__init__.py __all__ list
3. __init__.py _FULL_CONFIG tuples

Usage:
    python sort_registrations.py [--check]

    --check: Only check if files are sorted, exit 1 if not (for CI)
"""
import argparse
import ast
import re
import sys
from collections import Counter
from pathlib import Path

from ruamel.yaml import YAML


def sort_operators_yaml(yaml_path: Path, check_only: bool = False) -> bool:
    """Sort operators.yaml entries by id field using structured YAML parsing."""
    yaml = YAML()
    yaml.preserve_quotes = True
    yaml.indent(mapping=2, sequence=4, offset=2)
    yaml.width = 4096  # prevent line wrapping

    data = yaml.load(yaml_path)

    if "ops" not in data or not data["ops"]:
        print(f"Warning: 'ops' section not found or empty in {yaml_path}")
        return True

    ops = data["ops"]
    ids = [op["id"] for op in ops]

    # Detect duplicates
    dupes = {k: v for k, v in Counter(ids).items() if v > 1}
    if dupes:
        print(f"❌ Error: Found {len(dupes)} duplicate operator ID(s) in {yaml_path}:")
        for dup_id, count in sorted(dupes.items()):
            print(f"    - '{dup_id}' appears {count} times")
        print("    Please fix duplicates manually before sorting.")
        return False

    sorted_ids = sorted(ids, key=str.casefold)
    is_sorted = ids == sorted_ids

    if check_only:
        if not is_sorted:
            print(f"❌ {yaml_path} is not sorted")
            for i, (u, s) in enumerate(zip(ids, sorted_ids)):
                if u != s:
                    print(f"  First mismatch at position {i}: '{u}' should be '{s}'")
                    break
        return is_sorted

    if is_sorted:
        print(f"✅ {yaml_path} already sorted")
        return True

    data["ops"].sort(key=lambda op: op["id"].casefold())

    with open(yaml_path, "w") as f:
        yaml.dump(data, f)
    print(f"✅ Sorted {yaml_path}")
    return True


def sort_ops_init_all(init_path: Path, check_only: bool = False) -> bool:
    """Sort ops/__init__.py __all__ list."""
    content = init_path.read_text()

    # Find __all__ list
    all_match = re.search(r"(__all__\s*=\s*\[)(.*?)(\n\])", content, re.DOTALL)

    if not all_match:
        print(f"Warning: __all__ not found in {init_path}")
        return True

    prefix = all_match.group(1)
    all_body = all_match.group(2)
    suffix = all_match.group(3)

    # Parse entries
    entries = []
    for line in all_body.split("\n"):
        stripped = line.strip()
        if stripped and stripped.startswith('"'):
            match = re.match(r'"([^"]+)"', stripped)
            if match:
                entries.append(match.group(1))

    sorted_entries = sorted(entries, key=str.casefold)
    is_sorted = sorted_entries == entries

    if check_only:
        if not is_sorted:
            print(f"❌ {init_path} __all__ is not sorted")
            for i, (u, s) in enumerate(zip(entries, sorted_entries)):
                if u != s:
                    print(f"  First mismatch at position {i}: '{u}' should be '{s}'")
                    break
        return is_sorted

    if is_sorted:
        print(f"✅ {init_path} __all__ already sorted")
        return True

    # Reconstruct with proper formatting
    new_all_body = '\n    "' + '",\n    "'.join(sorted_entries) + '",'
    new_content = (
        content[: all_match.start()]
        + prefix
        + new_all_body
        + suffix
        + content[all_match.end() :]
    )

    init_path.write_text(new_content)
    print(f"✅ Sorted {init_path} __all__")
    return True


def sort_full_config(init_path: Path, check_only: bool = False) -> bool:
    """Sort _FULL_CONFIG in __init__.py."""
    content = init_path.read_text()
    try:
        tree = ast.parse(content)
    except SyntaxError as error:
        print(f"❌ {init_path}: {error}")
        return False

    value = next(
        (
            node.value
            for node in tree.body
            if isinstance(node, ast.Assign)
            and isinstance(node.value, (ast.Tuple, ast.List))
            and any(
                isinstance(target, ast.Name) and target.id == "_FULL_CONFIG"
                for target in node.targets
            )
        ),
        None,
    )
    if value is None:
        print(f"Warning: _FULL_CONFIG not found in {init_path}")
        return True

    lines = content.splitlines(keepends=True)
    entries = []
    previous_end = value.lineno
    for entry in value.elts:
        start, end = entry.lineno - 1, entry.end_lineno
        if start < previous_end or end >= value.end_lineno:
            print(f"❌ {init_path}: _FULL_CONFIG requires one entry per logical line")
            return False

        # Conditional and unpacked registrations keep their positions.
        if isinstance(entry, ast.Tuple) and entry.elts:
            key = entry.elts[0]
            if isinstance(key, ast.Constant) and isinstance(key.value, str):
                while start > previous_end and lines[start - 1].lstrip().startswith("#"):
                    start -= 1
                entries.append((key.value, start, end, lines[start:end]))
        previous_end = end

    sorted_entries = sorted(entries, key=lambda entry: entry[0].casefold())
    if entries == sorted_entries:
        print(f"✅ {init_path} _FULL_CONFIG already sorted")
        return True
    if check_only:
        print(f"❌ {init_path} _FULL_CONFIG is not sorted by key.casefold()")
        return False

    for (_, start, end, _), (_, _, _, source) in zip(
        reversed(entries), reversed(sorted_entries)
    ):
        lines[start:end] = source

    updated = "".join(lines)
    try:
        ast.parse(updated)
    except SyntaxError as error:
        print(f"❌ {init_path}: sorting would produce invalid Python ({error})")
        return False

    init_path.write_text(updated)
    print(f"✅ Sorted {init_path} _FULL_CONFIG")
    return True


def sort_vendor_init(init_path: Path, check_only: bool = False) -> bool:
    """Sort a vendor backend ops/__init__.py: both import lines and __all__ list."""
    content = init_path.read_text()

    # --- Sort import lines ---
    # Match lines like: from .xxx import yyy
    import_lines = []
    other_lines_before = []
    other_lines_after = []
    in_imports = False
    past_imports = False

    for line in content.splitlines(keepends=True):
        if re.match(r"^from \.\w+ import ", line):
            in_imports = True
            import_lines.append(line)
        elif in_imports and not past_imports:
            # Blank line or continuation right after imports — check if it's a
            # multi-line import (parenthesized)
            if line.strip() == "" and import_lines:
                # Gap between import block and __all__ — end of imports
                past_imports = True
                other_lines_after.append(line)
            elif line.strip().startswith(")"):
                # End of multi-line import
                import_lines.append(line)
            elif not line.strip().startswith("from") and import_lines:
                # Continuation of multi-line import (indented names)
                import_lines.append(line)
            else:
                past_imports = True
                other_lines_after.append(line)
        elif not in_imports:
            other_lines_before.append(line)
        else:
            other_lines_after.append(line)

    if not import_lines:
        # No imports to sort — just check __all__
        return sort_ops_init_all(init_path, check_only)

    # Group multi-line imports: collect "from .xxx import (\n  ...\n)" as one block
    import_blocks = []  # (sort_key, block_text)
    i = 0
    raw_imports = import_lines
    while i < len(raw_imports):
        line = raw_imports[i]
        match = re.match(r"^from \.(\w+) import ", line)
        if match:
            module = match.group(1)
            if "(" in line and ")" not in line:
                # Multi-line import — collect until closing )
                block = [line]
                i += 1
                while i < len(raw_imports) and ")" not in raw_imports[i]:
                    block.append(raw_imports[i])
                    i += 1
                if i < len(raw_imports):
                    block.append(raw_imports[i])
                    i += 1
                import_blocks.append((module, "".join(block)))
            else:
                import_blocks.append((module, line))
                i += 1
        else:
            i += 1

    sorted_imports = sorted(import_blocks, key=lambda x: x[0])
    imports_sorted = sorted_imports == import_blocks

    # --- Sort __all__ list ---
    after_text = "".join(other_lines_after)
    all_match = re.search(r"(__all__\s*=\s*\[)(.*?)(\n\])", after_text, re.DOTALL)

    all_sorted_ok = True
    if all_match:
        entries = []  # (sort_key, original_line)
        for aline in all_match.group(2).split("\n"):
            stripped = aline.strip()
            if not stripped:
                continue
            if stripped.startswith("#"):
                # Comment line — extract name if it looks like a commented-out entry
                m = re.search(r'"([^"]+)"', stripped)
                sort_key = m.group(1) if m else None
                entries.append((sort_key, aline))
            elif stripped.startswith('"'):
                m = re.match(r'"([^"]+)"', stripped)
                if m:
                    entries.append((m.group(1), aline))

        sortable = [(k, v) for k, v in entries if k is not None]
        unsortable = [(k, v) for k, v in entries if k is None]
        if unsortable:
            print(
                f"❌ Error: {len(unsortable)} entries in {init_path} __all__ could not be parsed:"
            )
            for _, line in unsortable:
                print(f"    - {line.strip()}")
            print("    Please fix them manually before sorting.")
            return False
        sorted_sortable = sorted(sortable, key=lambda x: x[0])
        all_sorted_ok = sorted_sortable == sortable
        sorted_entries = sorted_sortable
    else:
        sorted_entries = []
        sortable = []
        all_sorted_ok = True

    is_sorted = imports_sorted and all_sorted_ok

    if check_only:
        if not imports_sorted:
            print(f"❌ {init_path} imports are not sorted")
            for idx, (u, s) in enumerate(zip(import_blocks, sorted_imports)):
                if u[0] != s[0]:
                    print(
                        f"  First mismatch at position {idx}: '{u[0]}' should be '{s[0]}'"
                    )
                    break
        if not all_sorted_ok:
            print(f"❌ {init_path} __all__ is not sorted")
            for idx, (u, s) in enumerate(zip(sortable, sorted_sortable)):
                if u[0] != s[0]:
                    print(
                        f"  First mismatch at position {idx}: '{u[0]}' should be '{s[0]}'"
                    )
                    break
        if is_sorted:
            print(f"✅ {init_path} already sorted")
        return is_sorted

    if is_sorted:
        print(f"✅ {init_path} already sorted")
        return True

    # Reconstruct file
    new_content = "".join(other_lines_before)
    new_content += "".join(text for _, text in sorted_imports)

    if all_match:
        # Rebuild __all__ sorted, preserving original line formatting
        before_all = after_text[: all_match.start()]
        after_all = after_text[all_match.end() :]
        new_all_body = "\n" + "\n".join(line for _, line in sorted_entries)
        new_content += (
            before_all
            + all_match.group(1)
            + new_all_body
            + all_match.group(3)
            + after_all
        )
    else:
        new_content += "".join(other_lines_after)

    init_path.write_text(new_content)
    print(f"✅ Sorted {init_path}")
    return True


def sort_all(repo_root: Path, check_only: bool = False) -> bool:
    """Sort all registration files under the given repo root.

    Returns True if all files are sorted (or were successfully fixed).
    Can be imported by other tools (e.g. orchestrator) to sort worktree files.
    """
    files_to_check = [
        (repo_root / "conf" / "operators.yaml", sort_operators_yaml, "operators.yaml"),
        (
            repo_root / "src" / "flag_gems" / "ops" / "__init__.py",
            sort_ops_init_all,
            "ops/__init__.py __all__",
        ),
        (
            repo_root / "src" / "flag_gems" / "__init__.py",
            sort_full_config,
            "__init__.py _FULL_CONFIG",
        ),
    ]

    all_sorted = True
    for file_path, sort_func, name in files_to_check:
        if not file_path.exists():
            print(f"Warning: {file_path} not found")
            continue

        try:
            sorted_ok = sort_func(file_path, check_only=check_only)
            if not sorted_ok:
                all_sorted = False
                if not check_only:
                    print("\n❌ Stopped due to errors. Fix issues and re-run.")
                    return False
        except Exception as e:
            print(f"❌ Error processing {name}: {e}")
            import traceback

            traceback.print_exc()
            return False

    return all_sorted


def main():
    parser = argparse.ArgumentParser(
        description="Sort FlagGems registrations alphabetically",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=__doc__,
    )
    parser.add_argument(
        "--check", action="store_true", help="Only check, do not modify"
    )
    parser.add_argument(
        "--repo-root",
        type=Path,
        default=None,
        help="Path to repo root (default: infer from script location)",
    )
    parser.add_argument(
        "--vendor-init",
        type=Path,
        default=None,
        help="Path to a vendor backend ops/__init__.py to sort (imports + __all__)",
    )
    args = parser.parse_args()

    # --vendor-init mode: sort a single vendor __init__.py and exit
    if args.vendor_init:
        ok = sort_vendor_init(args.vendor_init, check_only=args.check)
        sys.exit(0 if ok else 1)

    repo_root = args.repo_root or Path(__file__).parent.parent

    ok = sort_all(repo_root, check_only=args.check)
    if args.check:
        if ok:
            print("\n✅ All files are properly sorted")
            sys.exit(0)
        else:
            print("\n❌ Some files are not sorted. Run without --check to fix.")
            sys.exit(1)
    elif ok:
        print("\n✅ Done")
    else:
        sys.exit(1)


if __name__ == "__main__":
    main()

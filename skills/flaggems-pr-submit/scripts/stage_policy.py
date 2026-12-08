"""Read the target repository's CI stage version policy without importing it."""

import ast
import subprocess
from pathlib import Path

import yaml

CI_CHECK = "tools/ci_checks/check_operators_yaml.py"
OPERATOR_FILES = ("conf/operators.yaml", "conf/deprecated_operators.yaml")


def minimum_stage_version(repo, upstream_ref=None):
    if upstream_ref:
        result = subprocess.run(
            ["git", "show", f"{upstream_ref}:{CI_CHECK}"],
            cwd=repo, capture_output=True, text=True,
        )
        if result.returncode:
            ref = subprocess.run(
                ["git", "rev-parse", "--verify", upstream_ref],
                cwd=repo, capture_output=True, text=True,
            )
            if ref.returncode:
                raise ValueError(f"无法读取目标分支 {upstream_ref}，请先 fetch 对应上游分支")
            return None  # Older target branches may not have this CI check.
        source = result.stdout
    else:
        path = Path(repo) / CI_CHECK
        if not path.is_file():
            return None
        source = path.read_text()

    for node in ast.parse(source).body:
        if isinstance(node, ast.Assign):
            targets = node.targets
        elif isinstance(node, ast.AnnAssign):
            targets = [node.target]
        else:
            continue
        if any(
            isinstance(t, ast.Name) and t.id == "MIN_NEW_STAGE_VERSION"
            for t in targets
        ):
            value = ast.literal_eval(node.value)
            if (
                not isinstance(value, (tuple, list))
                or not value
                or any(type(v) is not int for v in value)
            ):
                raise ValueError(f"{CI_CHECK} 中 MIN_NEW_STAGE_VERSION 不是非空整数版本")
            return tuple(value)
    return None


def normalize_new_stages(stages, minimum):
    """Keep stage names; raise old new-operator versions to the CI minimum."""
    if not isinstance(stages, list) or not stages:
        raise ValueError("stages 必须是非空列表，请在 worktree 中补充")
    normalized = []
    for stage in stages:
        if not isinstance(stage, dict) or not stage:
            raise ValueError(f"stage 条目必须是非空映射: {stage!r}")
        updated = dict(stage)
        if minimum is not None:
            for name, version in stage.items():
                try:
                    parsed = tuple(int(part) for part in str(version).strip().split("."))
                except ValueError:
                    raise ValueError(f"stage {name!r} 的版本无效: {version!r}") from None
                if parsed < minimum:
                    updated[name] = ".".join(map(str, minimum))
        normalized.append(updated)
    return normalized


def base_operator_ids(repo, upstream_ref):
    """Match CI: active and deprecated ids in the PR base are existing operators."""
    ids = set()
    for path in OPERATOR_FILES:
        result = subprocess.run(
            ["git", "show", f"{upstream_ref}:{path}"],
            cwd=repo, capture_output=True, text=True,
        )
        if result.returncode:
            continue
        data = yaml.safe_load(result.stdout)
        if isinstance(data, dict) and isinstance(data.get("ops"), list):
            ids.update(op.get("id") for op in data["ops"] if isinstance(op, dict))
    return ids

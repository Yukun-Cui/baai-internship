"""Resolve backward task names independently of their forward implementation.

This module only reads source/metadata; it never imports torch or a GPU backend.
It is also loaded by auto_gen so both ends enforce the same contract.
"""

import ast
from dataclasses import dataclass
from pathlib import Path

import yaml


def read_tree(path):
    try:
        return ast.parse(Path(path).read_text())
    except (OSError, SyntaxError):
        return ast.Module(body=[], type_ignores=[])


def full_config_entries(tree):
    """Return complete registration tuples, including nested dispatch options."""
    result = []
    for node in tree.body:
        if not isinstance(node, ast.Assign):
            continue
        if not any(
            isinstance(t, ast.Name) and t.id == "_FULL_CONFIG" for t in node.targets
        ):
            continue
        if not isinstance(node.value, (ast.Tuple, ast.List)):
            continue
        for item in node.value.elts:
            if (
                isinstance(item, (ast.Tuple, ast.List))
                and len(item.elts) >= 2
                and isinstance(item.elts[0], ast.Constant)
                and isinstance(item.elts[1], ast.Name)
            ):
                result.append(item)
    return result


def registrations(repo):
    tree = read_tree(Path(repo) / "src/flag_gems/__init__.py")
    return {item.elts[0].value: item.elts[1].id for item in full_config_entries(tree)}


def ops_exports(repo):
    """Read public bindings and __all__ without importing FlagGems."""
    bindings, public = {}, set()
    for node in read_tree(Path(repo) / "src/flag_gems/ops/__init__.py").body:
        if isinstance(node, ast.ImportFrom) and node.module:
            for alias in node.names:
                bindings[alias.asname or alias.name] = (node.module, alias.name)
        if (
            isinstance(node, ast.Assign)
            and any(
                isinstance(target, ast.Name) and target.id == "__all__"
                for target in node.targets
            )
            and isinstance(node.value, (ast.List, ast.Tuple))
        ):
            public.update(
                item.value
                for item in node.value.elts
                if isinstance(item, ast.Constant) and isinstance(item.value, str)
            )
    return bindings, public


def marked_functions(tree, mark):
    for node in ast.walk(tree):
        if not isinstance(node, ast.FunctionDef) or not node.name.startswith("test_"):
            continue
        for deco in node.decorator_list:
            target = deco.func if isinstance(deco, ast.Call) else deco
            if (
                isinstance(target, ast.Attribute)
                and target.attr == mark
                and ast.unparse(target.value) == "pytest.mark"
            ):
                yield node
                break


def marked_file(repo, folder, task, forward):
    root = Path(repo) / folder
    preferred = root / f"test_{task.lstrip('_')}.py"
    candidates = [preferred, root / f"test_{forward.lstrip('_')}.py"]
    candidates.extend(sorted(root.glob("test_*.py")))
    marks = {task.lstrip("_"), "underscore" + task} if task.startswith("_") else {task}
    for path in dict.fromkeys(candidates):
        try:
            content = path.read_text()
            if not any(f"pytest.mark.{mark}" in content for mark in marks):
                continue
            tree = ast.parse(content)
        except (OSError, SyntaxError):
            continue
        if any(list(marked_functions(tree, mark)) for mark in marks):
            return str(path.relative_to(repo))
    return str(preferred.relative_to(repo))


@dataclass(frozen=True)
class BackwardContract:
    task_name: str
    mode: str
    forward_name: str
    kernel_module: str
    test_file: str
    benchmark_file: str

    @property
    def autograd(self):
        return self.mode == "autograd"


def resolve_backward_contract(repo, task, forward_name=None):
    repo = Path(repo)
    is_backward = "_backward" in task
    forward = forward_name or (task[:-9] if task.endswith("_backward") else task)
    config = registrations(repo)
    dispatch = []
    yaml_path = repo / "conf/operators.yaml"
    if is_backward and yaml_path.is_file():
        data = (
            yaml.load(
                yaml_path.read_text(),
                Loader=getattr(yaml, "CSafeLoader", yaml.SafeLoader),
            )
            or {}
        )
        entry = next(
            (e for e in data.get("ops", []) if e.get("id") in {task, task.lstrip("_")}),
            {},
        )
        dispatch = entry.get("for", [])
        if not forward_name and len(dispatch) == 1 and "backward" not in dispatch[0]:
            forward = config.get(dispatch[0], dispatch[0])
    direct = any(
        key.split(".")[0] == task or value == task for key, value in config.items()
    )
    autograd = is_backward and (
        bool(forward_name)
        or any("backward" not in key for key in dispatch)
        or (not direct and forward in config.values())
    )
    wrapper = forward if autograd else task
    module = wrapper
    for node in read_tree(repo / "src/flag_gems/ops/__init__.py").body:
        if (
            isinstance(node, ast.ImportFrom)
            and node.module
            and node.module.startswith("flag_gems.ops.")
        ):
            if any((a.asname or a.name) == wrapper for a in node.names):
                module = node.module.removeprefix("flag_gems.ops.")
                break
    # Some generators create the module before updating ops/__init__.py.
    if not (repo / f"src/flag_gems/ops/{module}.py").is_file():
        for candidate in (task, task.lstrip("_"), wrapper, wrapper.lstrip("_")):
            if (repo / f"src/flag_gems/ops/{candidate}.py").is_file():
                module = candidate
                break
    mode = "autograd" if autograd else ("aten" if is_backward else "forward")
    return BackwardContract(
        task,
        mode,
        forward if autograd else task,
        module,
        (
            marked_file(repo, "tests", task, forward)
            if is_backward
            else f"tests/test_{task.lstrip('_')}.py"
        ),
        (
            marked_file(repo, "benchmark", task, forward)
            if is_backward
            else f"benchmark/test_{task.lstrip('_')}.py"
        ),
    )


def _scope(tree, mark, roots=None):
    """Include marked tests and their local helpers/classes transitively."""
    selected = list(marked_functions(tree, mark)) if roots is None else list(roots)
    definitions = {
        n.name: n for n in tree.body if isinstance(n, (ast.FunctionDef, ast.ClassDef))
    }
    seen = {n.name for n in selected}
    for node in selected:
        for ref in ast.walk(node):
            if (
                isinstance(ref, ast.Name)
                and ref.id in definitions
                and ref.id not in seen
            ):
                seen.add(ref.id)
                selected.append(definitions[ref.id])
    return ast.Module(body=selected, type_ignores=[])


def implementation_modules(repo, contract):
    """Include the forward module and its task-specific backward kernels."""
    modules = [contract.kernel_module]
    if contract.autograd:
        bindings, _ = ops_exports(repo)
        binding = bindings.get(contract.task_name)
        if binding and binding[0].startswith("flag_gems.ops."):
            module = binding[0].removeprefix("flag_gems.ops.")
            if module not in modules:
                modules.append(module)
        for module in modules:
            path = Path(repo) / f"src/flag_gems/ops/{module}.py"
            for node in read_tree(path).body:
                if isinstance(node, ast.ImportFrom) and node.module:
                    candidate = node.module.removeprefix("flag_gems.ops.")
                    if (
                        node.module.startswith("flag_gems.ops.")
                        and candidate == contract.task_name
                        and candidate not in modules
                        and (Path(repo) / f"src/flag_gems/ops/{candidate}.py").is_file()
                    ):
                        modules.append(candidate)
    return modules


def _is_autograd_key(node):
    name = ast.unparse(node)
    return (
        name == "AUTOGRAD_DISPATCH_KEY"
        or name.split(".")[-1] == "Autograd"
        or (isinstance(node, ast.Constant) and node.value == "Autograd")
    )


def validate_backward_exports(repo, contract):
    """Backward Python exports and Autograd dispatch are separate contracts."""
    bindings, public = ops_exports(repo)
    missing = []
    for name in (contract.forward_name, contract.task_name):
        binding = bindings.get(name)
        if binding is None or not binding[0].startswith("flag_gems.ops."):
            missing.append(f"ops/__init__.py must import the public wrapper {name}")
        if name not in public:
            missing.append(f"ops/__init__.py __all__ must include {name}")
    binding = bindings.get(contract.task_name)
    if binding and binding[0].startswith("flag_gems.ops."):
        module, symbol = binding
        tree = read_tree(
            Path(repo) / "src" / Path(*module.split(".")).with_suffix(".py")
        )
        function = next(
            (
                n
                for n in tree.body
                if isinstance(n, ast.FunctionDef) and n.name == symbol
            ),
            None,
        )
        if function is None or any(
            "jit" in ast.unparse(decorator) for decorator in function.decorator_list
        ):
            missing.append(
                f"{contract.task_name} must export a host backward wrapper, not a Triton JIT kernel"
            )
    return missing


def validate_autograd_registration(repo, contract):
    """Require explicit Autograd fallthrough separately from Function.apply."""
    entries = full_config_entries(read_tree(Path(repo) / "src/flag_gems/__init__.py"))
    forward_entries = [
        item for item in entries if item.elts[1].id == contract.forward_name
    ]
    missing = []
    if not forward_entries:
        missing.append(
            f"_FULL_CONFIG must register the forward wrapper {contract.forward_name}"
        )
    keys = [item.elts[0].value for item in forward_entries]
    if len(keys) != len(set(keys)):
        missing.append(
            f"_FULL_CONFIG has duplicate forward registrations for {contract.forward_name}"
        )
    for item in forward_entries:
        if len(item.elts) < 4:
            missing.append(
                f"src/flag_gems/__init__.py: {item.elts[0].value} requires explicit Autograd fallthrough; Function.apply alone is insufficient"
            )
            continue
        extra = item.elts[3]
        if not isinstance(extra, (ast.Tuple, ast.List)):
            missing.append(
                f"{item.elts[0].value}: Autograd dispatch options must be explicit tuples"
            )
            continue
        has_fallthrough = False
        for option in extra.elts:
            if _is_autograd_key(option):
                missing.append(
                    f"{item.elts[0].value}: use (AUTOGRAD_DISPATCH_KEY, torch.library.fallthrough_kernel), not a bare Autograd key"
                )
            elif (
                isinstance(option, (ast.Tuple, ast.List))
                and option.elts
                and _is_autograd_key(option.elts[0])
            ):
                if (
                    len(option.elts) != 2
                    or ast.unparse(option.elts[1]) != "torch.library.fallthrough_kernel"
                ):
                    missing.append(
                        f"{item.elts[0].value}: Autograd override must use torch.library.fallthrough_kernel"
                    )
                else:
                    has_fallthrough = True
        if not has_fallthrough:
            missing.append(
                f"src/flag_gems/__init__.py: {item.elts[0].value} must include (AUTOGRAD_DISPATCH_KEY, torch.library.fallthrough_kernel)"
            )
    if any(
        item.elts[0].value == contract.task_name
        or item.elts[1].id == contract.task_name
        for item in entries
    ):
        missing.append(
            f"autograd task must not invent an ATen registration for {contract.task_name}"
        )
    return missing


def validate_autograd_contract(repo, contract, mark):
    """Static evidence of the autograd path; runtime accuracy remains mandatory."""
    if not contract.autograd:
        return []
    repo = Path(repo)
    missing = validate_backward_exports(repo, contract)
    missing.extend(validate_autograd_registration(repo, contract))
    tree = ast.Module(
        body=[
            node
            for module in implementation_modules(repo, contract)
            for node in read_tree(repo / f"src/flag_gems/ops/{module}.py").body
        ],
        type_ignores=[],
    )
    bindings, _ = ops_exports(repo)
    binding = bindings.get(contract.task_name)
    if binding:
        public_backward = next(
            (
                n
                for n in tree.body
                if isinstance(n, ast.FunctionDef) and n.name == binding[1]
            ),
            None,
        )
        if public_backward is not None and not any(
            isinstance(n, ast.Call) and isinstance(n.func, ast.Subscript)
            for n in ast.walk(_scope(tree, mark, [public_backward]))
        ):
            missing.append(
                f"public backward wrapper {contract.task_name} must reach a Triton kernel launch"
            )
    wrapper = next(
        (
            n
            for n in tree.body
            if isinstance(n, ast.FunctionDef) and n.name == contract.forward_name
        ),
        None,
    )
    applied = {
        n.func.value.id
        for n in ast.walk(wrapper or ast.Module(body=[], type_ignores=[]))
        if isinstance(n, ast.Call)
        and isinstance(n.func, ast.Attribute)
        and n.func.attr == "apply"
        and isinstance(n.func.value, ast.Name)
    }
    functions = [
        n
        for n in ast.walk(tree)
        if isinstance(n, ast.ClassDef)
        and n.name in applied
        and any(ast.unparse(b).endswith("Function") for b in n.bases)
    ]
    if not functions or not any(
        {"forward", "backward"}
        <= {m.name for m in n.body if isinstance(m, ast.FunctionDef)}
        for n in functions
    ):
        missing.append(
            f"{contract.forward_name} must call autograd.Function.apply with forward/backward methods"
        )
    for function in functions:
        backward = next(
            (
                n
                for n in function.body
                if isinstance(n, ast.FunctionDef) and n.name == "backward"
            ),
            None,
        )
        if backward is None:
            continue
        scope = _scope(tree, mark, [backward])
        if not any(
            isinstance(n, ast.Call) and isinstance(n.func, ast.Subscript)
            for n in ast.walk(scope)
        ):
            missing.append(
                f"{function.name}.backward must reach a Triton kernel launch"
            )
    test_tree = read_tree(repo / contract.test_file)
    tests = list(marked_functions(test_tree, mark))
    if not tests:
        missing.append(f"{contract.test_file}: missing @pytest.mark.{mark}")
    for test in tests:
        scope = _scope(test_tree, mark, [test])
        calls = [n for n in ast.walk(scope) if isinstance(n, ast.Call)]
        names = [ast.unparse(n.func) for n in calls]
        if not any(
            name == "torch.autograd.grad" or name.endswith(".backward")
            for name in names
        ):
            missing.append(
                f"{test.name}: must compute input gradients via autograd.grad or backward"
            )
        if not any(
            "requires_grad" == k.arg
            and isinstance(k.value, ast.Constant)
            and k.value.value is True
            for call in calls
            for k in call.keywords
        ) and not any(name.endswith(".requires_grad_") for name in names):
            missing.append(
                f"{test.name}: differentiable inputs must have requires_grad=True"
            )
        if f"flag_gems.{contract.forward_name}" not in names:
            missing.append(
                f"{test.name}: must exercise flag_gems.{contract.forward_name} directly"
            )
        if not any(
            name.endswith(("gems_assert_close", "gems_assert_equal")) for name in names
        ):
            missing.append(
                f"{test.name}: must compare input gradients with gems_assert_close/equal"
            )

    bench_tree = read_tree(repo / contract.benchmark_file)
    if not list(marked_functions(bench_tree, mark)):
        missing.append(f"{contract.benchmark_file}: missing @pytest.mark.{mark}")
    scope = _scope(bench_tree, mark)
    bench_calls = [n for n in ast.walk(scope) if isinstance(n, ast.Call)]
    configured = [n for n in bench_calls if any(k.arg == "op_name" for k in n.keywords)]
    for call in configured:
        kw = {k.arg: k.value for k in call.keywords}
        if (
            not isinstance(kw.get("is_backward"), ast.Constant)
            or kw["is_backward"].value is not True
        ):
            missing.append(
                f"{contract.benchmark_file}: backward benchmark requires is_backward=True"
            )
        if not isinstance(kw.get("op_name"), ast.Constant) or kw[
            "op_name"
        ].value != contract.task_name.lstrip("_"):
            missing.append(
                f"{contract.benchmark_file}: op_name must be {contract.task_name.lstrip('_')}"
            )
        if "torch_op" not in kw:
            missing.append(
                f"{contract.benchmark_file}: torch_op must be the reference forward callable"
            )
        if (
            "gems_op" not in kw
            or ast.unparse(kw["gems_op"]) != f"flag_gems.{contract.forward_name}"
        ):
            missing.append(
                f"{contract.benchmark_file}: set gems_op=flag_gems.{contract.forward_name}"
            )
    if not configured:
        missing.append(
            f"{contract.benchmark_file}: no marked backward benchmark configuration found"
        )
    return missing

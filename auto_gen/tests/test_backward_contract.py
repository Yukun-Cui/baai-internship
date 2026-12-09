"""CPU-only regression tests for generation and skill backward contracts."""

import ast
from pathlib import Path
import sys
import textwrap

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "skills/flaggems-pr-submit/scripts"))
sys.path.insert(0, str(ROOT / "auto_gen"))

from backward_contract import (  # noqa: E402
    full_config_entries,
    implementation_modules,
    registrations,
    resolve_backward_contract,
    validate_autograd_contract,
)
from extract_from_worktree import (
    insert_autograd_exports,
    insert_full_config,
)  # noqa: E402
from sort_registrations import sort_full_config  # noqa: E402
from validate_operator import (
    infer_aten_ops_from_worktree,
    validate_operator,
)  # noqa: E402

FALLTHROUGH = """(
        "xxx",
        xxx,
        None,
        (
            (
                AUTOGRAD_DISPATCH_KEY,
                torch.library.fallthrough_kernel,
            ),
        ),
    )"""


def write(repo, relative, text):
    path = repo / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(textwrap.dedent(text).lstrip("\n"))
    return path


def make_repo(repo, config='("xxx", xxx)', split=False):
    backward = """
        def xxx_backward(grad, x):
            return backward_kernel[(1,)](grad, x)
    """
    impl = """
        class XxxFunction(torch.autograd.Function):
            @staticmethod
            def forward(ctx, x):
                ctx.save_for_backward(x)
                return forward_impl(x)

            @staticmethod
            def backward(ctx, grad):
                return xxx_backward(grad, ctx.saved_tensors[0])

        def xxx(x):
            return XxxFunction.apply(x)
    """
    if split:
        impl = (
            "from flag_gems.ops.xxx_backward import xxx_backward\n"
            + textwrap.dedent(impl)
        )
        write(repo, "src/flag_gems/ops/xxx_backward.py", backward)
    else:
        impl = textwrap.dedent(impl) + textwrap.dedent(backward)
    write(repo, "src/flag_gems/ops/xxx.py", impl)
    imports = "from flag_gems.ops.xxx import xxx\n"
    imports += "from flag_gems.ops.%s import xxx_backward\n" % (
        "xxx_backward" if split else "xxx"
    )
    write(
        repo,
        "src/flag_gems/ops/__init__.py",
        imports + '__all__ = [\n    "xxx",\n    "xxx_backward",\n]\n',
    )
    write(
        repo, "src/flag_gems/__init__.py", "_FULL_CONFIG = (\n    " + config + ",\n)\n"
    )
    write(
        repo,
        "conf/operators.yaml",
        """
        ops:
          - id: xxx_backward
            for: [xxx]
            labels: [aten, KernelGen]
            stages: [{alpha: '5.6'}]
    """,
    )
    write(
        repo,
        "tests/test_xxx_backward.py",
        """
        @pytest.mark.xxx_backward
        def test_xxx_backward():
            x = torch.randn(3, requires_grad=True)
            ref = utils.to_reference(x).requires_grad_()
            got = flag_gems.xxx(x)
            expected = torch.xxx(ref)
            grad = torch.ones_like(got)
            actual = torch.autograd.grad(got, x, grad)
            reference = torch.autograd.grad(expected, ref, grad)
            utils.gems_assert_close(actual[0], reference[0])
    """,
    )
    write(
        repo,
        "benchmark/test_xxx_backward.py",
        """
        @pytest.mark.xxx_backward
        def test_xxx_backward():
            bench = ExistingBenchmark(op_name="xxx_backward", torch_op=torch.xxx,
                gems_op=flag_gems.xxx, is_backward=True)
            bench.run()
    """,
    )
    return repo


def errors(repo):
    contract = resolve_backward_contract(repo, "xxx_backward")
    assert contract.autograd
    return validate_autograd_contract(repo, contract, "xxx_backward")


@pytest.mark.parametrize("config", ['("xxx", xxx)', FALLTHROUGH])
@pytest.mark.parametrize("split", [False, True])
def test_autograd_export_and_dispatch_modes(tmp_path, config, split):
    repo = make_repo(tmp_path, config, split)
    assert errors(repo) == []
    assert validate_operator(str(repo), "xxx_backward", [])["valid"]
    assert infer_aten_ops_from_worktree(str(repo), "xxx") == ["xxx"]
    assert registrations(repo) == {"xxx": "xxx"}
    if split:
        assert implementation_modules(
            repo, resolve_backward_contract(repo, "xxx_backward")
        ) == ["xxx", "xxx_backward"]


@pytest.mark.parametrize("part", ["import", "__all__"])
def test_missing_backward_export_is_rejected(tmp_path, part):
    repo = make_repo(tmp_path)
    path = repo / "src/flag_gems/ops/__init__.py"
    text = path.read_text()
    if part == "import":
        text = text.replace("from flag_gems.ops.xxx import xxx_backward\n", "")
    else:
        text = text.replace('    "xxx_backward",\n', "")
    path.write_text(text)
    assert any(part in error and "xxx_backward" in error for error in errors(repo))


def test_exporting_jit_kernel_as_backward_is_rejected(tmp_path):
    repo = make_repo(tmp_path)
    path = repo / "src/flag_gems/ops/xxx.py"
    path.write_text(
        path.read_text().replace("def xxx_backward(", "@triton.jit\ndef xxx_backward(")
    )
    assert any("host backward wrapper" in error for error in errors(repo))


def test_exported_backward_stub_is_rejected(tmp_path):
    repo = make_repo(tmp_path)
    path = repo / "src/flag_gems/ops/xxx.py"
    path.write_text(
        path.read_text().replace("return backward_kernel[(1,)](grad, x)", "return grad")
    )
    assert any("public backward wrapper" in error for error in errors(repo))


@pytest.mark.parametrize(
    "override",
    [
        "(AUTOGRAD_DISPATCH_KEY,)",
        "((AUTOGRAD_DISPATCH_KEY, xxx),)",
        "((AUTOGRAD_DISPATCH_KEY,),)",
    ],
)
def test_invalid_autograd_override_is_rejected(tmp_path, override):
    repo = make_repo(tmp_path, f'("xxx", xxx, None, {override})')
    assert any("Autograd" in error for error in errors(repo))


def test_duplicate_forward_and_invented_backward_registration_rejected(tmp_path):
    repo = make_repo(tmp_path)
    path = repo / "src/flag_gems/__init__.py"
    path.write_text(
        '_FULL_CONFIG = (("xxx", xxx), ("xxx", xxx), ("xxx_backward", xxx_backward))\n'
    )
    missing = errors(repo)
    assert any("duplicate forward" in error for error in missing)
    assert any("invent an ATen registration" in error for error in missing)


def test_fallthrough_does_not_replace_function_apply(tmp_path):
    repo = make_repo(tmp_path, FALLTHROUGH)
    path = repo / "src/flag_gems/ops/xxx.py"
    path.write_text(
        path.read_text().replace(
            "return XxxFunction.apply(x)", "return forward_impl(x)"
        )
    )
    assert any("autograd.Function.apply" in error for error in errors(repo))


def test_independent_aten_backward_keeps_direct_mode(tmp_path):
    repo = make_repo(tmp_path)
    write(
        repo,
        "src/flag_gems/__init__.py",
        '_FULL_CONFIG = (("xxx_backward", xxx_backward),)\n',
    )
    write(
        repo,
        "conf/operators.yaml",
        "ops:\n  - id: xxx_backward\n    for: [xxx_backward]\n",
    )
    contract = resolve_backward_contract(repo, "xxx_backward")
    assert contract.mode == "aten"
    assert validate_autograd_contract(repo, contract, "xxx_backward") == []


def test_extract_updates_full_dispatch_tuple_and_preserves_neighbors(tmp_path):
    source = make_repo(tmp_path / "source", FALLTHROUGH)
    target = make_repo(tmp_path / "target")
    path = target / "src/flag_gems/__init__.py"
    original = '# header\n_FULL_CONFIG = (\n    ("aaa", aaa),  # keep aaa\n    ("xxx", xxx),  # keep xxx\n    ("zzz", zzz),  # keep zzz\n)\n'
    path.write_text(original)
    insert_full_config("xxx", source, target, dry_run=True)
    assert path.read_text() == original
    insert_full_config("xxx", source, target, dry_run=False)
    updated = path.read_text()
    entries = full_config_entries(ast.parse(updated))
    assert [n.elts[0].value for n in entries] == ["aaa", "xxx", "zzz"]
    assert ast.dump(entries[1], include_attributes=False) == ast.dump(
        full_config_entries(
            ast.parse((source / "src/flag_gems/__init__.py").read_text())
        )[0],
        include_attributes=False,
    )
    assert '    ("aaa", aaa),  # keep aaa\n' in updated
    assert '    ("zzz", zzz),  # keep zzz\n' in updated
    assert "# keep xxx" in updated
    insert_full_config("xxx", source, target, dry_run=False)
    assert path.read_text() == updated


@pytest.mark.parametrize(
    "content",
    [
        "_FULL_CONFIG = ()\n",
        '_FULL_CONFIG = (("zzz", zzz),)\n',
        '_FULL_CONFIG = (\n    ("zzz", zzz),\n)\n',
    ],
)
def test_extract_inserts_complete_new_registration(tmp_path, content):
    source = make_repo(tmp_path / "source", FALLTHROUGH)
    target = make_repo(tmp_path / "target")
    path = write(target, "src/flag_gems/__init__.py", content)
    insert_full_config("xxx", source, target, dry_run=False)
    entries = full_config_entries(ast.parse(path.read_text()))
    entry = next(n for n in entries if n.elts[0].value == "xxx")
    assert len(entry.elts) == 4
    assert "fallthrough_kernel" in ast.unparse(entry)


@pytest.mark.parametrize("split", [False, True])
def test_export_extraction_preserves_public_names_and_is_idempotent(tmp_path, split):
    source = make_repo(tmp_path / "source", split=split)
    target = make_repo(tmp_path / "target")
    path = write(
        target,
        "src/flag_gems/ops/__init__.py",
        """
        from flag_gems.ops.xxx import xxx  # preserve forward
        from flag_gems.ops.zzz import zzz
        __all__ = [
            "xxx",  # preserve comment
            "zzz",
        ]
    """,
    )
    contract = resolve_backward_contract(source, "xxx_backward")
    old = path.read_text()
    insert_autograd_exports(contract, source, target, dry_run=True)
    assert path.read_text() == old
    insert_autograd_exports(contract, source, target, dry_run=False)
    updated = path.read_text()
    assert '"xxx_backward",' in updated
    assert (
        f'from flag_gems.ops.{"xxx_backward" if split else "xxx"} import xxx_backward'
        in updated
    )
    assert "from flag_gems.ops.xxx import xxx  # preserve forward" in updated
    assert '"xxx",  # preserve comment' in updated
    insert_autograd_exports(contract, source, target, dry_run=False)
    assert path.read_text() == updated


def test_generation_sort_preserves_nested_dispatch_tuple(tmp_path):
    source = make_repo(tmp_path, FALLTHROUGH)
    path = source / "src/flag_gems/__init__.py"
    path.write_text(
        '_FULL_CONFIG = (\n    ("zzz", zzz),\n    '
        + FALLTHROUGH
        + ',\n    ("aaa", aaa),\n)\n'
    )
    before = {
        n.elts[0].value: ast.dump(n, include_attributes=False)
        for n in full_config_entries(ast.parse(path.read_text()))
    }
    assert sort_full_config(path)
    entries = full_config_entries(ast.parse(path.read_text()))
    assert [n.elts[0].value for n in entries] == ["aaa", "xxx", "zzz"]
    assert {
        n.elts[0].value: ast.dump(n, include_attributes=False) for n in entries
    } == before
    assert sort_full_config(path, check_only=True)

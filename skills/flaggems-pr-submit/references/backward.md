# Backward 任务

任务名（例如 `baddbmm_backward`）、真实 wrapper（`baddbmm`）、实现模块
（`baddbmm.py`）可能不同。`backward_contract.py` 通过 YAML、`_FULL_CONFIG` 和
`ops/__init__.py` 解析它们，不导入 GPU 库；生成端复用同一份解析和静态校验。

## 两种调用方式

| 场景 | 实现和注册 | accuracy | benchmark |
| --- | --- | --- | --- |
| 存在对应独立 ATen backward | 真实 backward wrapper 和 schema | 直接比较 backward 输出 | 直接调用 backward，默认 `is_backward=False` |
| 无独立 ATen backward | 前向 wrapper 调 `autograd.Function.apply`，backward 调公开的 Triton host 接口；只保留真实前向 ATen 注册 | 两套独立输入和图，相同 out_grad，各自求所有可微输入梯度 | 前向 callables，`is_backward=True`，显式 `gems_op=flag_gems.<forward>` |

先核对当前 worktree 的 schema 和已有 precedent，不能仅凭名字推断 schema。
特别是 loss / attention 等公共前向名、ATen 名、模块名常有差异。

## Autograd 实现与 metadata

- `forward` 保存反向所需张量（`ctx.save_for_backward`）和标量参数；`backward`
  根据 `ctx.needs_input_grad` 计算所需梯度，返回项与 `.apply` 输入一一对应。
  不可微输入和非 Tensor 参数对应 `None`；广播输入梯度按输入 shape 归约。
- 在现有前向模块中补反向，或由前向模块导入任务专属 backward 模块。必须提供
  `<task_backward>(...)` host 接口封装 Triton 启动，`Function.backward` 调它；
  `src/flag_gems/ops/__init__.py` 同时 import 前向和 backward 接口，并在 `__all__` 中公开两者，
  让 `flag_gems.<task_backward>` 可直接调用。禁止把 JIT kernel 当公开接口导出。
- **两个初始化文件都必须更新，公开 backward 接口和 Autograd dispatch 接入分别验收**。没有独立 ATen schema
  不代表不导出 Python backward。`_FULL_CONFIG` 仍只登记真实 forward，不虚构 backward schema。
  `src/flag_gems/__init__.py` 必须按下例为已有 forward 条目添加显式 fallthrough，
  完整保留多行及嵌套选项，不重复追加。不能仅保留 `("baddbmm", baddbmm)`，
  `.apply()` 不能替代这项配置，也不能用裸 key 替代 fallthrough 配对。
- YAML backward id 和 mark 是任务名；没有独立 backward 时 `for` 指向真实前向
  ATen 注册，不能填写不存在的 `baddbmm_backward`。保留已有前向 metadata。
  新 backward 条目带 `aten` / `KernelGen`，stage 按实际情况填写；版本下限由提取器
  从目标 base CI 的 `MIN_NEW_STAGE_VERSION` 读取，不固定版本号。
- 同时维护 source/impl/canonical 命名时，前向 impl 名是语义关联，不是待纠正的旧名。
  提取器不会把它统一改成 backward；`.name_plan` 会记录 mode、forward 和 module。

```python
from flag_gems.ops.xxx import xxx, xxx_backward  # ops/__init__.py
# __all__ 中也包含 "xxx" 和 "xxx_backward"

# src/flag_gems/__init__.py 的真实 forward 注册：
(
    "xxx",
    xxx,
    None,
    ((AUTOGRAD_DISPATCH_KEY, torch.library.fallthrough_kernel),),
),
```

参考 [renorm backward PR #10014](https://github.com/flagos-ai/FlagGems/pull/10014)。
静态门禁分别核对 import、`__all__`、host 接口定义、`.apply()`/Triton 链路及 dispatch 配置。
提取器同时迁移公开 backward 的独立实现模块，更新已存在的前向配置，并保持操作幂等。

## Accuracy 与已有 mark 迁移

可新建 `tests/test_<backward>.py`，也可复用现有前向测试文件中的 backward case。
后者将该 case 的函数级 mark 从前向名改成 backward 名；允许这一范围内的已有
测试修改，保留其它用例和原有测试逻辑。提取器按 backward mark 更新同名定义，
不会因“已有同名函数”而跳过这次 mark 迁移。

输入启用 `requires_grad=True`；参考输入用 `utils.to_reference` 独立复制。
PyTorch 前向与直接 `flag_gems.<forward>` 前向分别建图，禁止 `use_gems()`。
同一个 out_grad 适配参考端 dtype/device 后分别求导，对每个可微输入用
`utils.gems_assert_close` 比较梯度。仅比较前向输出不算 backward 测试。
覆盖需要的 reduction、广播、多输入、非连续布局和部分输入求导组合。

共享测试和 benchmark 命令必须指定 `-m <backward>`，确保选到非零用例。
提交脚本另跑 `--ref=cpu --quick` 的 autograd accuracy pass，验证参考梯度的设备处理。
静态门禁验证可见的 `.apply`、反向 kernel 调用、求梯度、requires_grad 和 benchmark
配置；它不能证明每个梯度数值正确，仍须通过真实设备测试。

## Benchmark 与 PR 数据

复用前向 benchmark 类；非 pointwise 保留 `set_shapes`。典型配置：

```python
@pytest.mark.baddbmm_backward
def test_baddbmm_backward():
    bench = BaddbmmBenchmark(
        op_name="baddbmm_backward",
        torch_op=torch.baddbmm,
        gems_op=flag_gems.baddbmm,
        dtypes=consts.FLOAT_DTYPES,
        is_backward=True,
    )
    bench.run()
```

框架会给位置参数中的浮点张量启用 requires_grad；自定义输入须确认实际参与求导的
输入集合正确，整数 label/mask 不求导。单个 Tensor 输出可以直接使用该计时路径；
多输出需按已有框架接口适配，不能静默丢掉有梯度的输出。

前向只构图一次且不计时；计时复用该图的
`torch.autograd.grad(..., retain_graph=True)`，包括 autograd 调用开销。
PR 不应称其为前向加反向总耗时或纯反向 kernel 延迟。
`gen_pr_description.py` 只统计匹配 backward 任务名的性能行；只有前向数据时
case 数为零，提交失败。通过完整性、accuracy、benchmark 和非空反向数据后才写 gate 标记。

CLI 用法保持不变，例如 `extract_from_worktree.py baddbmm_backward --repo-dir ...`
及 `submit_operator.py baddbmm_backward --repo-dir ...`。实现文件列表根据实际前向
模块生成，测试/benchmark 可来自共享文件；branch、commit、PR title 仍使用 backward 任务名。

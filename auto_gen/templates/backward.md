## Backward 任务专用规则（优先于上文的普通前向示例）

任务名 `{{OPERATOR}}` 表示反向能力，先查本 worktree 的 PyTorch schema 和已有实现，
区分独立 ATen backward 与通过前向 autograd 实现的 backward。禁止因名字含 backward
就假定 `torch.ops.aten.{{OPERATOR}}` 存在。

### 实现和注册

- 有独立且与本任务语义一致的 ATen backward：保持真实 schema、参数、wrapper 和注册；
  accuracy/benchmark 直接调用该 backward，不设置 `is_backward=True`（否则测成二阶梯度）。
- 没有独立 ATen backward：复用/修改实际前向模块（例如 `baddbmm.py`），定义
  `torch.autograd.Function`；`forward` 用 `ctx.save_for_backward` 保存反向所需张量，
  标量参数存 ctx，`backward` 启动 Triton kernel，根据 `ctx.needs_input_grad` 计算所需梯度，
  返回值数量和输入参数一一对应，非 Tensor/不求导输入返回 `None`。
  前向 wrapper 必须通过 `Function.apply(...)` 进入；保留原有前向行为和已有注释。
- 提供可直接调用的 host 接口 `{{OPERATOR}}(...)`，封装反向 Triton kernel 的启动，
  `Function.backward` 调用该接口。即使没有对应 ATen schema，也必须能通过
  `flag_gems.{{OPERATOR}}(...)` 调用；不得仅有私有反向 helper。
- `ops/__init__.py` 分别导入前向 wrapper 和 `{{OPERATOR}}`，并把两者加入 `__all__`。
  导出的是 Python host 接口，不是 `@triton.jit` kernel。
- **Python backward 导出与 Autograd dispatch 接入分别检查**：`_FULL_CONFIG` 只注册真实
  forward，不虚构 ATen backward；需要显式 Autograd fallthrough 时，更新已有 forward
  条目为下面的完整配置，不重复追加同名注册，也不能只写裸 `AUTOGRAD_DISPATCH_KEY`。
  文档中的 `.apply()` 方式若不需要额外 dispatch override，可保留 `("forward_name", forward_name)`；
  `.apply()` 接入和公开 backward 导出仍都必须存在。

```python
(
    "forward_name",  # 替换成真实 forward ATen 名
    forward_name,    # 替换成真实 forward wrapper
    None,
    ((AUTOGRAD_DISPATCH_KEY, torch.library.fallthrough_kernel),),
),
```

- 无独立 backward 的 YAML 条目：id 为 `{{OPERATOR}}`（去前导下划线规则照旧），
  `for` 指向真实前向 ATen 名；已有前向条目保持原样，backward 条目带 `aten` 和 `KernelGen`，
  stage 按实际情况填写；版本参考仓库 CI 的 `MIN_NEW_STAGE_VERSION`（如有），不固定版本号。
  若已有 backward 元数据，以本仓库真实语义为准，
  不得创建一个不存在的 schema 来凑齐注册。
- 核心反向计算仍须使用 Triton，禁止用 PyTorch 反向计算冒充实现。

### 精度测试

优先新增 `tests/test_{{OPERATOR}}.py`；已有前向共享文件中的 backward case 可原地复用，
将该 case 原有前向 mark **改为** `@pytest.mark.{{OPERATOR}}`，保留其它前向 case。
这是“不得修改已有测试”规则针对 backward mark 迁移的有限例外。

无独立 backward 时必须验证完整 autograd 链路：

1. 对可微输入设置 `requires_grad=True`，使用 `utils.to_reference` 创建独立参考输入。
2. 参考前向使用 PyTorch；Gems 前向直接使用 `flag_gems.<forward>(...)`，禁止 `use_gems()`。
3. 创建同一份 `out_grad`（参考端按 reference 的设备/dtype 转换）；分别调用
   `torch.autograd.grad` 或 `.backward(out_grad)`；不共享两边的叶子张量或计算图。
4. 对**每个**可微输入的梯度用 `utils.gems_assert_close` 对比，不能只对比前向输出。
   覆盖多输入、广播 reduction、标量参数、reduction、非连续布局，以及仅部分输入求导。
5. 测试名/函数级 mark 必须含任务 backward 名；已有测试缺 backward mark 时做迁移。

### 性能测试

无独立 backward 时用前向 callable 构图、框架的 `is_backward=True` 路径计时。
`op_name` 显式设成 `{{OPERATOR}}`，mark 同名；`gems_op` 显式传前向 wrapper，
避免框架按 backward op_name 将公开的反向接口误当作前向 callable，或误测 PyTorch。

```python
@pytest.mark.{{OPERATOR}}
def test_{{OPERATOR}}():
    bench = ExistingForwardBenchmark(
        op_name="{{OPERATOR}}",
        torch_op=torch.nn.functional.forward_name,  # 换成真实的 PyTorch 前向
        gems_op=flag_gems.forward_name,             # 换成真实的 Gems 前向
        dtypes=consts.FLOAT_DTYPES,
        is_backward=True,
    )
    bench.run()
```

复用现有前向 benchmark 类（非 pointwise 保留 `set_shapes`）；确认本地 `benchmark/base.py`
会给可微输入启用 requires_grad，自定义输入尤其要检查整数 label/mask 不求导。
前向只运行一次且不计时；计时的是复用该计算图的
`torch.autograd.grad(..., retain_graph=True)`，包括 autograd 调用开销。
不要描述为“前向加反向总耗时”或“纯反向 kernel 延迟”。

运行 accuracy 和 benchmark 时均加 `-m {{OPERATOR}}`，确认收集到非零用例且有反向性能数据。
最后 JSON 的 `aten_ops_registered` 填**真实注册名**（autograd 模式为前向名），
`files_created`/`files_modified` 填实际实现模块和测试路径，不为凑模板生成空 backward 模块。

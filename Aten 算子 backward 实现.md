# Aten 算子 backward 实现

对于没有独立注册的 aten::xxx\_backward 函数，需要使用 autograd 引擎实现反向调用。

一个新开发的反向算子，需要完成以下部分：

1. 实现反向计算的 Triton Kernel。

2. 将反向计算接入 PyTorch Autograd。

3. 注册反向算子，使其能够通过 FlagGems 接口调用。

4. 补充反向正确性测试。

5. 补充反向性能 Benchmark。

6. 在算子元数据中登记反向算子。



## 算子注册与导出

修改 src/flag\_gems/ops/**init**\.py

增加 backward 接口导入：

```JSON
from flag_gems.ops.xxx import xxx_backward
```

并在 `all` 中增加

```JSON
"xxx_backward",
```

参考 PR：https://github\.com/flagos\-ai/FlagGems/pull/10014



## 修改 src/flag\_gems/**init**\.py

增加对应的 Autograd Dispatch 注册配置：

```JSON
(
    "xxx",
    xxx,
    None,
    ((AUTOGRAD_DISPATCH_KEY,
      torch.library.fallthrough_kernel),),
),
```

这里的重点不是注册一个名为 xxx`_backward` 的 ATen 算子，而是调整算子的 Dispatch 行为。

它让 Autograd 能够继续处理梯度，而不是被 FlagGems 对 forward 算子的注册直接截断。

这一点需要特别注意：**Autograd 接入和 backward kernel 的导出是两件不同的事，需要分别检查**



参考PR：https://github\.com/flagos\-ai/FlagGems/pull/10014



## **算子元数据登记**

文件：`conf/operators.yaml`

```YAML
- id: xxx_backward
  description: blablabla.
  for:
    - xxx
  labels:
    - aten
    - KernelGen
  kind:
    - Math
  stages:
    - alpha: '5.6'
```



- `id: xxx_backward`：将反向实现作为独立的算子能力登记。

- `for: xxx`：说明这个 backward 算子对应哪个 forward 算子。



参考PR: https://github\.com/flagos\-ai/FlagGems/pull/10014



## **算子实现方式**

算子内部定义一个 `autograd.Function`，`forward` 里 `ctx.save_for_backward`，`backward` 里启动反向 Triton kernel，然后入口函数调 `.apply()`：

- `BaddbmmFunction`：`forward` 保存 `A, B, bias` 和 `alpha/beta`，`backward` 按 `ctx.needs_input_grad` 计算 `grad_bias/grad_A/grad_B`

- `MarginRankingLossOp`：同样的模式，反向走 `_margin_ranking_loss_backward_kernel`

- `GeluAndMul`：`gelu_and_mul` 入口直接 `GeluAndMul.apply(x, y, approximate)`

这种情况下 `_FULL_CONFIG` 里只写 `("baddbmm", baddbmm)` 即可，autograd 由 `Function.apply` 自动接管，无需额外 dispatch key。



**算子参考实现**：

https://github\.com/flagos\-ai/FlagGems/blob/master/src/flag\_gems/ops/nll\_loss\_nd\.py\#L275

https://github\.com/flagos\-ai/FlagGems/blob/master/src/flag\_gems/ops/baddbmm\.py\#L183\-L213

https://github\.com/flagos\-ai/FlagGems/blob/master/src/flag\_gems/ops/margin\_ranking\_loss\.py\#L230\-L293

https://github\.com/flagos\-ai/FlagGems/blob/master/src/flag\_gems/runtime/backend/\_enflame/fused/gcu300/gelu\_and\_mul\.py\#L111\-L131

https://github\.com/flagos\-ai/FlagGems/pull/10014



## **精度测试实现方式**

不直接调 `aten::xxx_backward`，而是走完整的 autograd 链路：输入设 `requires_grad=True`，分别用 PyTorch 参考实现和 FlagGems 实现做前向，再用 `torch.autograd.grad`（或 `.backward()`）对同一个 `out_grad` 求输入梯度，最后逐个对比。



以 `test_baddbmm_backward` 为例（`BaddbmmFunction` 就是方式一实现）：

1. 输入创建时带 `requires_grad=True`，并用 `to_reference` 复制一份参考输入 test\_baddbmm\.py:60\-73

2. 参考前向用 `torch.baddbmm`，被测前向用 `flag_gems.baddbmm`

3. 构造同一个 `out_grad`，两边分别 `torch.autograd.grad(out, inputs, grad)` 拿到各输入梯度

4. `gems_assert_close` 逐个对比 `grad_bias / grad_A / grad_B`

同样的模式还见于：

- `test_silu_and_mul`：`torch.autograd.grad(res_out, (inp1, inp2), out_grad)` 对比两个输入梯度

- `test_scaled_dot_product_attention_legacy_backward`：用 `.backward(dout)` 后读 `q.grad / k.grad / v.grad` 对比



**精度测试参考实现**：

https://github\.com/flagos\-ai/FlagGems/blob/master/tests/test\_nll\_loss\_backward\.py\#L41\-L87

https://github\.com/flagos\-ai/FlagGems/blob/master/tests/test\_baddbmm\.py\#L100\-L134

https://github\.com/flagos\-ai/FlagGems/blob/master/tests/test\_silu\_and\_mul\.py\#L26\-L46

https://github\.com/flagos\-ai/FlagGems/blob/master/tests/test\_scaled\_dot\_product\_attention\.py

https://github\.com/flagos\-ai/FlagGems/pull/10014



## **性能测试实现方式**

benchmark 框架本身就内置了对方式一的支持：`Benchmark.get_latency` 里有 `is_backward` 分支，会先跑一次前向拿到 `out`，然后把被测函数换成 `torch.autograd.grad((out,), xs, grad_outputs=(dout,), retain_graph=True)` 来计时——和精度测试用的是同一条 autograd 链路。



`get_latency` 中 `is_backward=True` 时的逻辑：

- 先 `out = fn()` 跑一次前向，构造 `dout = torch.randn_like(out)`；

- 从 `args` 里筛出 `requires_grad` 的张量作为 `xs`；

- 被计时的 `fn` 替换为 `torch.autograd.grad(..., retain_graph=True)`。

KERNEL 模式下还会把 `grad_to_none=xs` 传给 `triton.testing.do_bench`，每次迭代前清空梯度，避免 `.grad` 累积影响计时。



`test_softmax_backward` 就是方式一的 benchmark 写法：复用前向的 `UnaryReductionBenchmark` 和 `torch.nn.functional.softmax` 作为 `torch_op`，只加 `is_backward=True`。

```Plain Text
bench = base.UnaryReductionBenchmark(
    op_name="softmax",
    torch_op=torch.nn.functional.softmax,
    dtypes=consts.FLOAT_DTYPES,
    is_backward=True,
)
```

这样 `torch_op`（PyTorch softmax 的 autograd）和 `gems_op`（FlagGems 的 `autograd.Function`）各自走"前向 \+ `autograd.grad`"，测出来的就是反向 kernel 的延迟对比。



- 注意 benchmark 测的是"前向建图 \+ 反向"的 `autograd.grad` 调用（`retain_graph=True` 使每次迭代复用同一张图），不是单独反向 kernel 的纯净延迟；前向只跑一次不计时。

- 输入需要带 `requires_grad`，否则 `xs` 为空、`autograd.grad` 无的放矢；`generate_tensor_input` 生成的张量默认不带 `requires_grad`，所以 `UnaryReductionBenchmark` 等类内部应会处理（该部分未在片段中展示，若你的 input\_fn 自定义，需确认输入设了 `requires_grad=True`）。



**性能测试参考实现**：

https://github\.com/flagos\-ai/FlagGems/blob/master/benchmark/test\_nll\_loss\_nd\.py\#L75\-L84

https://github\.com/flagos\-ai/FlagGems/blob/master/benchmark/test\_softmax\.py\#L36\-L48

https://github\.com/flagos\-ai/FlagGems/pull/10014



## **需要实现的反向算子列表**


注意需要在测试的 pytest mark 写上对应的 backward 名字，如果有些已有测试，但是没有写 backward，需要改成 backward

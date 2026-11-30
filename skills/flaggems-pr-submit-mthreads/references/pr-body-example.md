# PR body 成品参考

在 Phase 6 撰写或批量修改 PR body 时读取本文件。

格式来源：[PR #10296](https://github.com/flagos-ai/FlagGems/pull/10296)。下面保存的是
[PR #10666](https://github.com/flagos-ai/FlagGems/pull/10666) 在本次会话确认后的完整正文，
保留全部 18 行实测结果，仅补齐 Markdown 标题和表格之间的空行。

使用时保留标题层级和顺序：正文标题 → Summary → Testing → Performance → 算子小标题 →
逐 dtype 的性能明细表 → 算术平均值表 → Files Changed。正文使用英文。

- 替换算子名、实现说明、实际测试和 benchmark 路径、marker、通过数、变更文件，以及全部实测数据。
  共享测试可以对应多个算子，例如本例的 `tests/test_foreach_ops.py`；不要从算子名猜测试路径。
- 示例中的算子、通过数、dtype、shape、延迟和加速比属于这一次验证，不是下一次提交的默认值。
  平均值必须包含该算子的全部有效 benchmark 结果，低于 1x 的行也保留；提交门槛服从当前用户要求。
- 默认保持下面的简洁正文，不自动添加统一的基准介绍句、提交门槛说明或 CI 安装 / 重跑过程。
  实际基准对象必须从测试代码和运行结果确认，异常仍在交付说明中如实报告；用户另有要求时遵从用户。
- 脚本输出也需要按本成品核对；不要把 Markdown 围栏、本文件的中文说明或其他算子的结果复制进 PR。

## 完整正文

```markdown
# [KernelGen][MThreads] Add _foreach_mul_List Moore Threads specialized operator

## Summary

Add a Moore Threads (MUSA) specialized Triton kernel for `_foreach_mul_List`, overriding the generic
implementation through the vendor backend registration. Pairwise multiplication of two tensor lists.

Contiguous tensors are processed in groups of up to 16 per launch, while non-contiguous layouts use explicit strides. Compiled kernels are cached per device and launched on the current stream; unsupported inputs fall back to the generic implementation.

## Testing

- Reused the existing upstream accuracy tests: `tests/test_foreach_ops.py` with `-m foreach_mul_list --ref=cpu` (7 passed
  on the MUSA device)
- Benchmarked with the existing `benchmark/test_foreach_ops.py` with `-m foreach_mul_list`
- Specialization confirmed active via the `GEMS_MTHREADS` debug log emitted by the vendored
  wrapper
- Registered only under the MUSA backend, so other devices keep their existing path

## Performance

### _foreach_mul_List

| dtype | Size | Torch Latency (ms) | Gems Latency (ms) | Speedup |
|-------|------|--------------------|-------------------|---------|
| float16 | 256, 256 | 0.030680 | 0.010880 | 2.820x |
| float16 | 512, 512 | 0.033920 | 0.032680 | 1.038x |
| float16 | 1024, 1024 | 0.125920 | 0.106520 | 1.182x |
| float16 | 1024 | 0.003920 | 0.006000 | 0.653x |
| float16 | 16384 | 0.009000 | 0.007100 | 1.268x |
| float16 | 262144 | 0.034640 | 0.032760 | 1.057x |
| float32 | 256, 256 | 0.025680 | 0.018280 | 1.405x |
| float32 | 512, 512 | 0.064560 | 0.060840 | 1.061x |
| float32 | 1024, 1024 | 0.196240 | 0.179560 | 1.093x |
| float32 | 1024 | 0.004080 | 0.006240 | 0.654x |
| float32 | 16384 | 0.009200 | 0.007520 | 1.223x |
| float32 | 262144 | 0.063560 | 0.061640 | 1.031x |
| bfloat16 | 256, 256 | 0.025280 | 0.010600 | 2.385x |
| bfloat16 | 512, 512 | 0.034520 | 0.032800 | 1.052x |
| bfloat16 | 1024, 1024 | 0.127000 | 0.106700 | 1.190x |
| bfloat16 | 1024 | 0.004000 | 0.006600 | 0.606x |
| bfloat16 | 16384 | 0.009280 | 0.005000 | 1.856x |
| bfloat16 | 262144 | 0.035040 | 0.032840 | 1.067x |

| Operator | Arithmetic Mean Speedup |
|----------|------------------------|
| _foreach_mul_List | **1.26x** |

## Files Changed

- `src/flag_gems/runtime/backend/_mthreads/ops/_foreach_mul_List.py`: Moore Threads Triton kernel + fallback
- `src/flag_gems/runtime/backend/_mthreads/ops/__init__.py`: Register import and `__all__`
```

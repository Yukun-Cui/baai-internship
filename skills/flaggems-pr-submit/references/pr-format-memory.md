# Mainline operator PR format

Use the following format for FlagGems mainline operator optimization PRs. The format is based on the accepted structure in PR #12951.

## Title

```text
[KernelGen][Nvidia] Optimize <operator> operator with Triton kernel
```

## Body

Use these sections in this order.

```markdown
## Summary
<one concise English paragraph>

## Testing
- Validated against reference on device with `<device test command>` (<result>).
- CPU reference quick tests with `<cpu reference command>` (<result>).
- Tested on <actual hardware>.

## Performance
Benchmark command `<benchmark command>`.

### <operator or variant>
<benchmark table>

| Operator | Arithmetic Mean Speedup |
|----------|------------------------|
| <operator or variant> | **<mean>** |

## Files Changed
- `src/flag_gems/<path>.py` — Triton operator optimization
```

For overloaded operators, add one `###` subsection and one arithmetic-mean table per variant. Keep the measured testing commands, hardware, benchmark rows, and speedups factual. Do not add baseline-comparison paragraphs or internal automation wording to the body.

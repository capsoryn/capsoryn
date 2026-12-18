# 性能测试

两个小型测试，原始数据在 [`bench/results/`](../../bench/results/)。

## 恢复

```bash
python bench/recovery.py --trials 100 --sandbox docker --out bench-results/recovery
```

每次试验都用脚本模型启动一次运行，在运行过程中的随机时刻用 `kill -9` 终止整个进程组，然后继续运行。只有当胶囊最终为 `completed`、成功检查恰好通过一次、并且 `verify` 通过时，才算恢复成功。各步骤混合了快速写文件、等待和一次写 200 个文件，所以终止也会落在提交过程中。

## 更换模型

```bash
python bench/switch_bench.py --model-a anthropic/claude-sonnet-5-5 --model-b openai/gpt-5
```

十个小型编程任务（`bench/tasks.py`），每个以三种方式运行：只用模型 A，只用模型 B，以及先用模型 A 跑两步再换成模型 B（`switch`，然后 `resume`）。它会报告每种条件下通过的任务数，以及步数、tokens 和费用，并为每次运行写一行原始 JSONL。

每个任务都带有一个测试文件。成功检查会先把测试文件的哈希与任务定义里保存的哈希比较（智能体无法更改任务定义），所以靠修改测试来过关的智能体会失败。每个任务的测试在初始文件上都会失败，在参考答案上都会通过。

`--model-a reference --model-b reference` 用脚本化的参考答案代替真实模型。这只能检验任务和测试框架，不能说明真实模型的表现。

## 结果

| 运行 | 摘要 | 原始数据 |
|---|---|---|
| 恢复，Docker，100 次终止（2026-12-17） | [摘要](../../bench/results/2026-12-17-recovery-docker/summary.md) | [trials.csv](../../bench/results/2026-12-17-recovery-docker/trials.csv) |
| 更换模型，参考答案自检（2026-12-17） | [摘要](../../bench/results/2026-12-17-switch-reference/summary.md) | [results.jsonl](../../bench/results/2026-12-17-switch-reference/results.jsonl) |
| 更换模型，GigaChat-2-Max 与 GigaChat-2-Pro（2026-12-18） | [摘要](../../bench/results/2026-12-18-switch-gigachat/summary.md) | [results.jsonl](../../bench/results/2026-12-18-switch-gigachat/results.jsonl) |

### GigaChat，2026-12-18

| 条件 | 通过 | 步数中位数 |
|---|---|---|
| 只用 GigaChat-2-Max | 6 / 10 | 7 |
| 只用 GigaChat-2-Pro | 4 / 10 | 6 |
| Max 跑两步，然后换 Pro | 7 / 10 | 8 |

怎样看待这些结果：

- 每个任务在每种条件下只运行了一次，所以 6 和 7 的差距可能只是偶然。这次测试说明中途交接的任务确实能完成，不说明更换模型会让结果更好。
- 两个模型来自同一家厂商。跨厂商更换还没有测过。
- 13 次失败中，5 次是模型改动了测试文件，被哈希检查拒绝；4 次写出的代码没有通过测试；3 次用完了步数；1 次始终没有从 API 得到答复。
- API 有时会卡住。因厂商错误而停下的运行会从检查点继续，每个阶段最多 3 次，并且仍受同一个步数预算限制：总共继续了 6 次，全部发生在只用 Pro 的运行中。调用在 120 秒后超时（`CAPSORYN_MODEL_TIMEOUT=120`）。
- 更早的一次尝试在 4 次运行后被停下，以便加入上述继续机制，随后 30 次运行全部重新开始。那次的结果没有计入。
- 30 个胶囊全部通过了 `verify`。

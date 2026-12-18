# 完整检查报告，2026-12-17

条目编号（A2、C3 等）对应项目的检查清单。本文记录 0.1.0 之前的一次完整检查。PASS 表示通过，FAIL 表示失败；程序打印的原始输出保留英文。

## 自动检查：干净的机器

在全新的 `python:3.12-slim` 容器里（只额外安装了 `git`）运行 `scripts/smoke.py`，通过宿主机的 Docker socket 使用 Docker 沙箱。重现方法：

```bash
python scripts/smoke.py --sandbox docker --crash-trials 10 --report smoke.md
```

- 日期：2026-12-17 21:59 UTC
- 机器：干净的 python:3.12-slim 容器（Python 3.12.16），Docker 沙箱
- 版本：capsoryn 0.0.1（胶囊规范 0.1）
- 用时：113 秒
- 结果：**37 项检查全部通过**

| 条目 | 结果 | 备注 |
|---|---|---|
| A2 能打印版本 | PASS | capsoryn 0.0.1 (capsule spec 0.1) |
| A3 没有密钥时的 doctor | PASS | 密钥显示为警告 |
| A5 没有 API 密钥也能运行脚本模型 | PASS |  |
| B1 new 创建清单、任务、工作区 git 仓库和事件 | PASS |  |
| B2 符合规范的 schema | PASS | valid (spec 0.1) |
| B3 运行完成且成功检查通过 | PASS | acceptance: python -m unittest -v |
| B4 每步一个检查点（外加最初的一个） | PASS | 5 步，6 个检查点 |
| B5 ls 显示状态为 completed | PASS | demo                     completed  fake:fake-script.json            2026-12-17T21:57:52 |
| C1 pause 在当前步骤后停止 | PASS | 状态为 paused |
| C2 resume 从当前检查点继续，不重复也不跳过 | PASS | head chain 6 checkpoints, files ['a.txt', 'b.txt', 'c.txt', 'd.txt'] |
| C3 中途 kill -9，然后 resume 恢复并完成 | PASS | 10 次运行在中途被终止 |
| C4 10 次随机终止都能恢复 | PASS | 10/10 完成（10 次在中途被终止） |
| C5 restore 重置工作区，之后的检查点保留为历史 | PASS | HEAD 89aece4fb8, 6 checkpoints kept |
| C6 运行中沙箱被终止：报错清楚，resume 可用 | PASS | 终止后的状态：paused |
| C7 预算上限干净地停止运行，状态完好 | PASS | max_tokens 150 reached |
| D1 switch 记录 model_switch，之后的步骤使用模型 B | PASS | 1 calls after the switch on fake:fake-92bb78dd.json |
| D2 更换模型后对话仍然有效 | PASS |  |
| D3 较小的上下文窗口会触发压缩 | PASS | 7 次压缩 |
| D4 换到没有密钥的厂商：报错清楚，胶囊不变 | PASS | error: openai/gpt-5 needs OPENAI_API_KEY. Set it and switch again; the capsule is unchanged. |
| E1 fork 创建 3 个分支，各有自己的工作区仓库 | PASS |  |
| E2 分支并行运行且互相隔离 | PASS | 3 个分支用时 1.3 秒 |
| E3 compare 显示每个分支的成功检查、tokens、费用、用时和改动 | PASS |  |
| E4 promote 采用一个分支，其他分支保留 | PASS |  |
| E5 分叉的分叉（两层） | PASS |  |
| F1 export 生成一个文件，inspect 无需导入即可读取 | PASS | 13049 字节 |
| F2 export 拒绝埋入的密钥并指出文件，没有绕过选项 | PASS |  |
| F3 导出文件中没有已配置的 API 密钥 | PASS | 此处没有配置密钥，检查的是埋入的那个 |
| F4 做到一半的胶囊导出再导入后能完成（同一台机器；两台机器由 CI 覆盖） | PASS |  |
| F5 损坏一个字节就会被拒绝 | PASS | error: archive contents differ from EXPORT.json (extra: [], missing: ['workspace.git/objects/e5/b9612c323c930da6dec50cb2 |
| F6 未知的规范主版本会被明确拒绝 | PASS | error: capsule uses spec '9.0'; this runtime supports 0.1 (major 0) |
| F7 导出、导入、再导出后，除了导入记录，所有内容哈希不变 | PASS | changed: ['events.jsonl', 'manifest.json'] |
| H1 verify：链条完整，并打印根哈希 | PASS | intact: 46 events, 10 checkpoint roots match, root 231ed9c416d59f9e3ca25e172ad3fdfee6ddfe5f914cfc33c84cf0c26ec0ccd1 |
| H2 改动一个事件会使 verify 失败，并指出 seq | PASS | BROKEN: chain broken at seq 4: hash mismatch (event was modified) |
| H3 删除一个事件会使 verify 失败 | PASS |  |
| H4 调换两个事件会使 verify 失败 | PASS |  |
| J5 沙箱没有对外网络（没有允许名单） | PASS |  |
| J6 fork 炸弹、内存耗尽和无限循环都被限制，宿主机正常 | PASS | fork 炸弹 5 秒，内存 1 秒，循环 6 秒 |

### 崩溃试验（原始数据）

| 试验 | 多久后终止（秒） | 在中途终止 | 有恢复事件 | 已完成 |
|---|---|---|---|---|
| 0 | 3.51 | True | True | True |
| 1 | 0.98 | True | True | True |
| 2 | 2.06 | True | True | True |
| 3 | 3.83 | True | True | True |
| 4 | 4.06 | True | True | True |
| 5 | 4.29 | True | True | True |
| 6 | 2.15 | True | True | True |
| 7 | 0.78 | True | True | True |
| 8 | 2.87 | True | True | True |
| 9 | 3.63 | True | True | True |

## 在构建主机上手动检查

| 条目 | 结果 | 备注 |
|---|---|---|
| H5–H8 凭证 | PASS | 演示胶囊发布在 Robinhood Chain 测试网（区块 166145034），另一个胶囊发布在主网（区块 140710250）；两者的 `verify --onchain` 都通过。在主网上同样，完全自洽的伪造能通过本地检查，但过不了 `--onchain`。改动一个事件会在本地被发现；重新计算过的哈希链会被检查点的根哈希发现；完全自洽的伪造能通过本地检查，但过不了 `--onchain`（退出码 1，对比 0）。 |
| H9 合约地址记录 | PASS | 测试网和主网地址记录在[链上凭证](chain.md)。 |
| I1–I3 控制台 | PASS | 胶囊列表与 `capsoryn ls` 一致（34 个胶囊）；经 Next.js 代理的实时事件：中位数 327 毫秒，最长 500 毫秒。 |
| I8 网页代码包里没有机密 | PASS | 已扫描 `.next/static`。 |
| J 安全 | PASS | fork 炸弹、3 GB 内存分配、无限循环和对外请求都被限制（见上面的自动检查）。从沙箱内植入的钩子不再在宿主机上执行（`tests/test_security.py`；见[安全模型](security.md)）。gitleaks 在所有仓库中均无发现。 |
| K2 快速上手在 5 分钟以内 | PASS | 把[快速上手](quickstart.md)的每条命令按顺序粘贴到全新容器：42 秒，包括 `pip install`。 |
| K5 没有提交私密内容 | PASS | 所有仓库中都没有 `.env`、密钥库或胶囊。 |
| 恢复测试 | PASS | 98 次在中途被终止的运行全部恢复（[性能测试](bench.md)）。 |

## 真实模型：GigaChat，2026-12-18

G 部分在 Sber 的 GigaChat（个人账户）上运行，使用 `examples/add-feature`，即 B3 的任务（12 步预算）。脚本为每个条目使用一个胶囊，逐个运行，因为个人版同一时间只接受一个请求；最初并行尝试时，三次运行中有两次收到 HTTP 429，运行时记录后干净地停止。LiteLLM 没有 GigaChat 的价格，所以费用显示为未定价。这里记录的运行用了 46k tokens（连同第一次尝试约 155k）。

| 条目 | 结果 | 证据 |
|---|---|---|
| G1 GigaChat-2-Max 运行任务 | PASS | 4 步完成，成功检查通过。 |
| G2 GigaChat-2-Pro，同上 | FAIL（模型） | 它的工具参数在文件内容里混入了多余的 JSON 标点（`",` 和缩进），所以 `calc.py` 无法解析；步数用完。 |
| G3 GigaChat-2，同上 | FAIL（模型） | 3 步后表示已完成，但没有写文件；成功检查未通过。 |
| G4 通过 Ollama 使用本地模型 | 跳过 | 可选条目。 |
| G5 中途更换 Max > Pro | PASS | Max 做了 2 步，`switch`，Pro 再用 2 步完成；成功检查通过。 |
| G6 三路分叉 + 比较 | PASS（运行时） | 在 cp-0001（尚未开始工作时）分叉给 Max、Pro 和 GigaChat-2；`compare` 给出排名：Max 用 4 步通过，另外两个没有写文件，成功检查未通过。 |
| G7 运行中厂商出错 | PASS | 损坏的凭据使运行失败，认证错误已记录，检查点保留；`switch` 到 Pro 并 `resume` 后继续。同一次运行中，厂商卡住 600 秒使该步失败，`resume` 完成了任务。 |

之后每个胶囊都通过了 `verify`。这次检查发现并修复了运行时的三个问题：LiteLLM 的 GigaChat 登录会跳过证书检查（现在用固定的俄罗斯可信根 CA 验证）；GigaChat-2-Max 和 -Pro 返回的文件内容带有转义换行（现在会解码，仅限 GigaChat）；模型调用没有自己的超时（现在是 300 秒，`CAPSORYN_MODEL_TIMEOUT`）。

## 尚未完成

| 条目 | 原因 |
|---|---|
| 在 Anthropic、OpenAI、Gemini 或 DeepSeek 上运行 G；跨厂商更换模型 | 需要这些厂商的 API 密钥。GigaChat 的结果见上。 |
| L 用真实模型演示 | 排练通过（`scripts/demo.sh`，105 秒）；正式录制需要密钥。 |
| K7 发布标签，M 上线 | 上线时进行。 |

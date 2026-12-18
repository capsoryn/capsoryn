# 工作原理

## 胶囊就是一个文件夹

```
~/.capsoryn/capsules/demo/
  manifest.json        名称、id、模型、状态、当前检查点、沙箱镜像
  task.json            目标、成功检查、预算
  events.jsonl         每个动作，各自以哈希与前一个相连
  state/
    transcript.jsonl   对话，格式不依赖任何厂商
    summary.md         较早的轮次被压缩时写入
  checkpoints/
    cp-0004.json       提交、对话长度、日志范围与根哈希、用量
    cp-0004.state/     该检查点时 state/ 的快照
  workspace/           智能体的文件：沙箱唯一能看到的文件夹
  workspace.git/       工作区的 git 历史，存放在沙箱之外
  receipts/
    anchors.json       链上凭证
```

这个格式就是 [Agent Capsule 规范](https://github.com/capsoryn/capsule-spec)。除了 API 密钥和沙箱镜像，恢复运行不需要这个文件夹以外的任何东西。

## 一次运行的步骤

1. 锁定胶囊。如果上一次运行中途死掉，先恢复。
2. 启动沙箱。
3. 重复下面的步骤，直到模型调用 `finish`：
   - 检查预算和暂停标记。
   - 准备发给模型的内容，放不下就压缩。
   - 调用模型，记录 `model_call`。
   - 逐个执行工具调用，记录 `tool_call` 和 `tool_result`。
   - 保存检查点：git 提交，写检查点文件，记录 `checkpoint`，最后移动当前检查点。
4. 在沙箱里执行成功检查，记录 `acceptance`。
5. 记录 `run_ended`。

**每一步一个检查点。** 写入顺序是固定的（提交、检查点文件、`checkpoint` 事件、清单里的当前检查点），所以无论在哪一刻崩溃，留下的要么是旧的当前检查点，要么是新的，绝不会各占一半。下次运行时，`recover` 会把工作区、对话长度和状态快照与当前检查点比较，并回滚所有更新的内容。一次崩溃的代价，就是当时正在进行的那一步。

**以日志为准。** 每个事件都保存一个 `sha256`，覆盖自身内容和前一个事件的哈希。每个检查点都保存自上一个检查点以来所有事件的 Merkle 根。编辑、删除或调换任何内容，都会让 `capsoryn verify` 失败。

**模型。** 所有调用都经过 [LiteLLM](https://github.com/BerriAI/litellm)，它支持的厂商都能用。对话以中立格式保存，每次调用时再转换，所以 `switch` 只改变下一次模型调用，别的都不变。当较小的模型放不下整段对话时，较早的轮次会为那次调用缩成摘要，完整对话仍留在胶囊里。

## 分叉、比较、采用

分叉是一个新胶囊：它的 `workspace.git/` 是父胶囊的副本，重置到该检查点的提交，并带有父胶囊到那一刻为止的对话。各分支并行运行，每个都有自己的沙箱。`compare` 按成功检查、费用、步数、用时和改动大小给它们排名。`promote` 把某个分支的提交和状态带回父胶囊。

## 搬运胶囊

`export` 写出一个 `.capsule` 文件：整个文件夹的 zstd 压缩 tar 包，外加每个文件的哈希清单。写入之前，它会扫描每个文件和 git 历史中的每个对象，只要发现像凭据的内容就拒绝导出。`import` 检查每个哈希、规范版本和日志，重置仓库的 git 配置，并记录一个 `migrate` 事件。

## 凭证

`capsoryn anchor` 向 Robinhood Chain 上的 `ReceiptRegistry` 合约发送一笔交易。交易会发出胶囊 id、检查点 id 和该检查点的日志根哈希，合约不存储任何内容。`verify --onchain` 读回这笔交易，检查事件、提交者和根哈希，并根据本地日志重新计算根哈希。见[链上凭证](chain.md)。

## 服务器与控制台

`capsoryn serve`（FastAPI）通过 HTTP 提供同样的操作，外加实时事件流（服务器推送事件）。每次运行都是独立的 `capsoryn run` 进程。`capsoryn-web`（Next.js）是这个 API 的客户端。托管模式下，服务器还会加上钱包登录、每个钱包一个胶囊文件夹，以及额度账本；见[安全模型](security.md)。

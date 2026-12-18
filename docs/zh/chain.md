# 链上凭证

凭证把检查点的日志根哈希写到 Robinhood Chain 上。之后，任何拿到胶囊的人都能检查它的日志是不是当初发布的那一份。

## 合约

`ReceiptRegistry`（[源代码](https://github.com/capsoryn/capsoryn-contracts)）没有所有者，也不存储数据。每次调用都会发出：

```solidity
event Anchored(bytes32 indexed capsuleId, bytes32 indexed checkpointId, bytes32 root, address indexed submitter);
```

| 网络 | 链 id | 地址 |
|---|---|---|
| Robinhood Chain 测试网 | 46630 | [`0x07b3205dC7f1aC7C7fa8492445d9544B6553c2Cb`](https://explorer.testnet.chain.robinhood.com/address/0x07b3205dC7f1aC7C7fa8492445d9544B6553c2Cb)（源代码已验证） |
| Robinhood Chain 主网 | 4663 | [`0x2a125dD8bE1FCA55ba5cfAf2BFAc815Afe1D9430`](https://robinhoodchain.blockscout.com/address/0x2a125dD8bE1FCA55ba5cfAf2BFAc815Afe1D9430)（2026-12-17 部署，区块 140707864；源代码已验证） |

## 发布凭证

```bash
pip install '.[chain]'
cast wallet new ~/.foundry/keystores my-anchor-key     # 只需一次；往里面转一点 ETH
capsoryn anchor demo --network rh-testnet --keystore ~/.foundry/keystores/my-anchor-key
```

默认发布当前检查点，也可以用 `--checkpoint` 指定。它会询问密钥库的密码；自动化场景可以用 `CAPSORYN_ANCHOR_KEY`（原始私钥）。一张凭证消耗 24,609 gas：在主网 0.02 gwei 时约为 0.0000005 ETH（[第一张主网凭证](https://robinhoodchain.blockscout.com/tx/0x3ece930983d8590086db2ce37687c91a28627e5f85452826af1dfca18955f5d7)）。交易保存在 `receipts/anchors.json` 中，并记录为 `anchor` 事件。

## 核对凭证

```bash
capsoryn verify demo --onchain
```

对每张凭证，它都会从链上读取交易并检查四件事：`Anchored` 事件来自该登记合约；提交者是 `anchors.json` 里的地址；链上的根哈希等于检查点里的根哈希；而且这个根哈希等于根据本地日志重新计算的结果。如果有人改写日志，并把所有哈希和根哈希都重新算到一致，本地检查会通过，但链上检查会失败。

任何人都可以为任何胶囊 id 发布凭证。只有在你信任提交者时，才应该信任这张凭证。

## 设置

| 变量 | 用途 |
|---|---|
| `CAPSORYN_RPC_RH_TESTNET` / `_RH_MAINNET` | 使用其他 RPC 端点（公共端点有频率限制） |
| `CAPSORYN_REGISTRY_<NET>` | 使用其他登记合约 |
| `CAPSORYN_CHAIN_ID_<NET>` | 覆盖链 id（用于本地测试链） |

id 的具体编码方式见规范第 10 节。

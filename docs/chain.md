# On-chain receipts

A receipt puts a checkpoint's log root on Robinhood Chain. Later, anyone with the capsule can check that its log is the one that was published.

## Contract

`ReceiptRegistry` ([source](https://github.com/capsoryn/capsoryn-contracts)) has no owner and no storage. Each call emits:

```solidity
event Anchored(bytes32 indexed capsuleId, bytes32 indexed checkpointId, bytes32 root, address indexed submitter);
```

| Network | Chain id | Address |
|---|---|---|
| Robinhood Chain testnet | 46630 | [`0x07b3205dC7f1aC7C7fa8492445d9544B6553c2Cb`](https://explorer.testnet.chain.robinhood.com/address/0x07b3205dC7f1aC7C7fa8492445d9544B6553c2Cb) (source verified) |
| Robinhood Chain mainnet | 4663 | not deployed yet |

## Publish a receipt

```bash
pip install '.[chain]'
cast wallet new ~/.foundry/keystores my-anchor-key     # once; fund it with a little ETH
capsoryn anchor demo --network rh-testnet --keystore ~/.foundry/keystores/my-anchor-key
```

It anchors the head checkpoint unless you pass `--checkpoint`. It asks for the keystore password; `CAPSORYN_ANCHOR_KEY` (a raw key) works for automation. A receipt used 24,609 gas on testnet (0.00000025 ETH at 0.01 gwei). The transaction is saved in `receipts/anchors.json` and logged as an `anchor` event.

## Check receipts

```bash
capsoryn verify demo --onchain
```

For each receipt it reads the transaction from the chain and checks four things: the `Anchored` event came from the registry, the submitter is the address in `anchors.json`, the root on chain equals the root in the checkpoint, and that root equals the root recomputed from the local log. If someone rewrites the log and recomputes every hash and root to match, local checks pass, but the chain check fails.

Anyone can publish a receipt for any capsule id. Trust a receipt only if you trust its submitter.

## Settings

| Variable | Use |
|---|---|
| `CAPSORYN_RPC_RH_TESTNET` / `_RH_MAINNET` | Use another RPC endpoint (the public ones are rate-limited) |
| `CAPSORYN_REGISTRY_<NET>` | Use another registry deployment |
| `CAPSORYN_CHAIN_ID_<NET>` | Override the chain id (for a local test chain) |

The exact encoding of the ids is in the spec, §10.

# 七步演示

`scripts/demo.sh` 一口气跑完整个演示。先用脚本模型排练（不需要密钥，约 2 分钟），再用真实模型录制。

```bash
scripts/demo.sh                                    # 排练
DASHBOARD=1 scripts/demo.sh                        # 排练，终端旁边打开网页控制台
PAUSE=1 DASHBOARD=1 \
MODEL_A=anthropic/claude-sonnet-5-5 MODEL_B=openai/gpt-5 \
FORK_MODELS=anthropic/claude-sonnet-5-5,openai/gpt-5,deepseek/deepseek-chat \
KEYSTORE=~/.foundry/keystores/my-anchor-key \
scripts/demo.sh                                    # 正式录制；每步之间按回车
```

设置 `DASHBOARD=1` 时，脚本会从 `../capsoryn-web`（或 `CAPSORYN_WEB`）构建并启动 [capsoryn-web](https://github.com/capsoryn/capsoryn-web)，打印出智能体的地址，并等你打开它。整个演示期间一直开着这一个页面：胶囊在 `kill -9` 时散开，在 `resume` 时合拢，更换模型时换掉核心，在机器之间移动，并在分叉时一分为多。它使用 7777 和 3000 端口（`API_PORT`、`WEB_PORT`），需要 `pnpm` 和服务器组件（`pip install '.[server]'`），演示结束时自动停止。

| 步骤 | 屏幕上 | 说明什么 |
|---|---|---|
| 1 | `capsoryn new demo --task …` | 一个胶囊：一项任务、一条成功检查、一个空的工作区 |
| 2 | 用模型 A 执行 `capsoryn run demo` | 每一步之后都有检查点 |
| 3 | 中途 `kill -9`，然后 `checkpoints`、`resume` | 没做完的那一步被回滚并重做，其他一点不丢 |
| 4 | `capsoryn switch demo --model <B>` | 同样的任务、文件和对话，在另一个模型上继续 |
| 5 | `export`，然后在第二台机器（主机名为 `machine-two` 的全新容器）上 `import` + `resume`，再以同一名称搬回来 | 胶囊就是一个文件，任何机器都能把工作做完 |
| 6 | `fork --from cp-0003 --models a,b,c --run`、`compare`、`promote` | 同一状态，三个模型并行，采用最好的结果 |
| 7 | `verify`，改动一个数字，`verify` 失败；`anchor`、`verify --onchain` | 篡改会被发现；根哈希在 Robinhood Chain 上，并附有浏览器链接 |

第 5 步和第 6 步与计划中的顺序对调，这样第二台机器才有没做完的工作可以继续。

## 录制之前

- 在录制用的机器上排练一遍。必须没有报错，也不需要手动修补。
- 为你使用的每个模型设置厂商密钥。第二台机器的容器会得到同样的密钥。
- 在你使用的网络上，往发布凭证的账户里转一点 ETH（主网用 `NETWORK=rh-mainnet`）。
- 使用真实模型时，用时会有变化：第 3 步在第四个检查点出现后立即终止运行。如果模型用更少的步数就解决了任务，请换一个稍大的任务。
- 把真实的限制说出来：换模型转移的是工作，不是模型的思路；凭证证明的是记录，不是结果。

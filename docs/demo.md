# Demo script

`scripts/demo.sh` runs the whole demo in one take. Rehearse it with the scripted models first (no keys, about 2 minutes), then record it with real ones.

```bash
scripts/demo.sh                                    # dry run
DASHBOARD=1 scripts/demo.sh                        # dry run with the web dashboard beside the terminal
PAUSE=1 DASHBOARD=1 \
MODEL_A=anthropic/claude-sonnet-5-5 MODEL_B=openai/gpt-5 \
FORK_MODELS=anthropic/claude-sonnet-5-5,openai/gpt-5,deepseek/deepseek-chat \
KEYSTORE=~/.foundry/keystores/my-anchor-key \
scripts/demo.sh                                    # the recording; Enter between steps
```

With `DASHBOARD=1` the script builds and starts [capsoryn-web](https://github.com/capsoryn/capsoryn-web) from `../capsoryn-web` (or `CAPSORYN_WEB`), prints the agent's address and waits while you open it. Keep that one page open for the whole demo: the capsule bursts at the `kill -9`, closes on `resume`, changes its cap at the switch, moves between machines and splits at the fork. It uses ports 7777 and 3000 (`API_PORT`, `WEB_PORT`), needs `pnpm` and the server extra (`pip install '.[server]'`), and stops when the demo ends.

| Step | On screen | What it shows |
|---|---|---|
| 1 | `capsoryn new demo --task …` | A capsule: a task, a success check, an empty workspace |
| 2 | `capsoryn run demo` on model A | A checkpoint after every step |
| 3 | `kill -9` mid-step, `checkpoints`, `resume` | The half-done step is rolled back and redone; nothing else is lost |
| 4 | `capsoryn switch demo --model <B>` | The same task, files and conversation continue on another model |
| 5 | `export`, then `import` + `resume` on machine 2 (a fresh container with hostname `machine-two`), then back under the same name | The capsule is one file; any machine can finish the work |
| 6 | `fork --from cp-0003 --models a,b,c --run`, `compare`, `promote` | One state, three models in parallel, the best result adopted |
| 7 | `verify`, one changed number, `verify` fails; `anchor`, `verify --onchain` | Tampering is caught; the root is on Robinhood Chain with an explorer link |

Steps 5 and 6 are swapped from the order in the plan, so that machine 2 has unfinished work to resume.

## Before you record

- Run the dry run on the recording machine. It must finish with no errors and no manual fixes.
- Set the provider keys for every model you use. Machine 2 gets the same keys passed into its container.
- Fund the anchoring key with a little ETH on the network you use (`NETWORK=rh-mainnet` for mainnet).
- With real models the timing varies: step 3 kills the run as soon as the fourth checkpoint exists. If a model solves the task in fewer steps, use a slightly bigger task.
- Say the honest limits out loud: switching moves the work, not the model's mind; a receipt proves the record, not the result.

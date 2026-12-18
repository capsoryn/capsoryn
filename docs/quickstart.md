# Quickstart

You need Python 3.11+, git and Docker. No API key: the first run uses a scripted model that is free and gives the same result every time.

```bash
git clone https://github.com/capsoryn/capsoryn && cd capsoryn
python3 -m venv .venv && . .venv/bin/activate
pip install .
capsoryn doctor
```

`doctor` should show `[ok]` for the sandbox, git and the data folder. Missing API keys show as `warn`; that's fine for now.

## Run an agent

```bash
capsoryn new demo --task examples/add-feature/task.json --script examples/add-feature/fake-script.json
capsoryn run demo
```

The agent writes `calc.py` and its tests in a Docker sandbox with no network, then the task's success check (`python -m unittest`) runs. You get one checkpoint per step:

```bash
capsoryn checkpoints demo
capsoryn verify demo        # the log is intact
```

## Go back

```bash
capsoryn restore demo cp-0002   # later checkpoints stay in the history
capsoryn resume demo
```

## Crash it

This copy of the example waits 5 seconds before running its tests, so there's time to kill it.

```bash
capsoryn new crashy --task examples/add-feature/task.json --script examples/add-feature/slow-script.json
capsoryn run crashy & sleep 3; kill -9 $!
capsoryn resume crashy      # rolls back the half-done step and carries on
```

## Fork it

```bash
capsoryn fork demo --from cp-0002 --models fake:examples/add-feature/fake-script.json,fake:examples/add-feature/fake-script.json --run
capsoryn compare demo
capsoryn promote demo demo.b1
```

## Move it

```bash
capsoryn export demo -o demo.capsule
capsoryn import demo.capsule --as demo-copy   # on this or any other machine
capsoryn show demo-copy
```

## Use a real model

The key stays in your environment and is never written into the capsule.

```bash
export ANTHROPIC_API_KEY=...
capsoryn new real --task examples/add-feature/task.json --model anthropic/claude-sonnet-5-5
capsoryn run real
export OPENAI_API_KEY=...
capsoryn switch real --model openai/gpt-5 && capsoryn resume real
```

Any model that [LiteLLM](https://docs.litellm.ai/docs/providers) supports works. For GigaChat (`gigachat/GigaChat-2-Max` and others), set `GIGACHAT_CREDENTIALS` to your authorization key and `GIGACHAT_SCOPE` to your account's scope; LiteLLM reports GigaChat calls as costing $0, so USD budgets don't limit them and the step budget does. Capsules live in `~/.capsoryn` (set `CAPSORYN_HOME` to change it).

## See it in a browser

```bash
pip install '.[server]' && capsoryn serve
```

Then run [capsoryn-web](https://github.com/capsoryn/capsoryn-web) (`pnpm install && pnpm dev`) and open http://localhost:3000.

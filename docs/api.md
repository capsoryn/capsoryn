# API

Everything the command line does to an agent, your own program can do over HTTP: create it, run it, follow it live, pause it, go back, fork it, change its model and check its record.

The API runs on your own computer, next to your agents. It needs no key.

## Start it

From your copy of the [repository](https://github.com/capsoryn/capsoryn), with the [quickstart](quickstart.md) done:

```bash
pip install '.[server]'
capsoryn serve
```

It answers on `http://127.0.0.1:7777`. Leave it running and use a second terminal in the same folder.

## Run an agent

Create one. This model is a script, so it is free and does the same thing every time:

```bash
curl -s http://127.0.0.1:7777/api/capsules \
  -H 'Content-Type: application/json' \
  -d '{
    "name": "api-demo",
    "goal": "Create calc.py with a function add(a, b), and tests for it.",
    "acceptance": "python -m unittest -v",
    "model": "fake:'"$PWD"'/examples/add-feature/fake-script.json"
  }'
```

For a real model, give its name instead, such as `"anthropic/claude-sonnet-5-5"`, and set its key in the terminal where `capsoryn serve` runs.

Start it. The answer comes at once and the agent works in the background:

```bash
curl -s http://127.0.0.1:7777/api/capsules/api-demo/run \
  -H 'Content-Type: application/json' -d '{}'
```

Read how it went:

```bash
curl -s http://127.0.0.1:7777/api/capsules/api-demo
```

`status` goes from `created` to `running` to `completed`. The same answer holds the task, the model, the current checkpoint and what the run has used so far.

## The same from Python

This needs nothing but the standard library. It creates an agent, follows it until it stops, then checks its record.

```python
import json
from pathlib import Path
from urllib.request import Request, urlopen

API = "http://127.0.0.1:7777/api/capsules"
SCRIPT = Path("examples/add-feature/fake-script.json").resolve()


def call(path="", body=None):
    data = None if body is None else json.dumps(body).encode()
    with urlopen(Request(API + path, data, {"Content-Type": "application/json"})) as r:
        return json.load(r)


call(body={"name": "py-demo", "goal": "Create calc.py with add(a, b), and tests.",
           "acceptance": "python -m unittest -v", "model": f"fake:{SCRIPT}"})
call("/py-demo/run", {})

with urlopen(f"{API}/py-demo/stream") as stream:
    for line in stream:
        if not line.startswith(b"data: "):
            continue
        event = json.loads(line[6:])
        if "type" in event:
            print(event["seq"], event["type"])
        elif not event["running"]:
            print("ended:", event["status"])
            break

print("record intact:", call("/py-demo/verify")["ok"])
```

## Every call

Bodies and answers are JSON. Paths that start with `/{name}` come after `/api/capsules`, as in `/api/capsules/api-demo/run`.

| Call | What it does | Body |
|---|---|---|
| `GET /api/capsules` | List your agents | |
| `POST /api/capsules` | Create an agent | `name`, `goal`, and optionally `model`, `acceptance` |
| `GET /{name}` | Status, task, model, usage and branches | |
| `DELETE /{name}` | Delete an agent and its files. There is no undo | |
| `POST /{name}/run` | Start or resume it | optionally `sandbox`, `max_steps`; `{}` for the defaults |
| `POST /{name}/pause` | Stop after the current step | |
| `POST /{name}/restore` | Go back to a checkpoint | `checkpoint` |
| `POST /{name}/switch` | Change the model | `model` |
| `POST /{name}/fork` | Start branches from a checkpoint | `checkpoint`, `models`, and optionally `run`, `sandbox` |
| `GET /{name}/compare` | Rank the branches | |
| `POST /{name}/promote` | Adopt a branch | `branch` |
| `GET /{name}/checkpoints` | The checkpoints | |
| `GET /{name}/transcript` | The whole conversation | |
| `GET /{name}/events` | The log. `?after=12` skips what you have; `?limit=` is 500 unless you set it | |
| `GET /{name}/stream` | The log, live | |
| `GET /{name}/verify` | Check the record. `?onchain=true` also checks its receipts | |

`GET /api/meta` gives the version and the networks. While the server runs, `http://127.0.0.1:7777/docs` shows every call with its fields and lets you try them.

Publishing a receipt isn't in the API, because it needs your signing key. Use [`capsoryn anchor`](chain.md).

## Follow a run live

`/stream` sends [server-sent events](https://developer.mozilla.org/docs/Web/API/Server-sent_events). It starts with the log so far, then stays open:

- `ev`: one log entry, with `seq`, `type`, `ts`, `data` and `hash`.
- `status`: `status` and `running`, sent at the start and whenever either changes.

To carry on after a lost connection, add `?after=` with the last `seq` you saw. Add `?follow=false` to get what there is and stop:

```bash
curl -s 'http://127.0.0.1:7777/api/capsules/api-demo/stream?follow=false'
```

## When something is wrong

Errors come as `{"detail": "..."}` with one of these codes:

| Code | Meaning |
|---|---|
| `400` | The request makes sense but can't be done, such as a name that is taken or an unknown checkpoint |
| `403` | The request came from another site, or under a name this server wasn't told about |
| `404` | No agent with that name |
| `409` | Not now: it is already running, already completed, or not running when you asked it to pause |
| `422` | A field is missing or has the wrong type |

## Keep it on your computer

The API has no sign-in: whoever can reach it can run agents with your model keys. It listens only on `127.0.0.1` and refuses requests that don't name this computer, so a web page you visit can't use it. Leave it that way. To use it from another machine, go through an SSH tunnel instead of changing `--host`. If you must open it under another name, add that name with `--allow-host`.

[app.capsoryn.xyz](https://app.capsoryn.xyz) is for people in a browser. It has no API keys yet, so programs should use the API on their own computer. What hosted mode protects is in the [security model](security.md).

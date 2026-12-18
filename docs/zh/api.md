# API

命令行能对智能体做的事，你自己的程序都可以通过 HTTP 来做：创建、运行、实时跟踪、暂停、回到之前、分叉、更换模型，以及检查它的记录。

API 运行在你自己的电脑上，就在你的智能体旁边。它不需要密钥。

## 启动

先完成[快速上手](quickstart.md)，然后在你的[代码仓库](https://github.com/capsoryn/capsoryn)副本里运行：

```bash
pip install '.[server]'
capsoryn serve
```

它在 `http://127.0.0.1:7777` 上应答。让它一直运行，在同一个文件夹里再开一个终端。

## 运行一个智能体

先创建一个。这里的模型是一段脚本，所以免费，而且每次做的事都一样：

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

要用真实模型，就换成模型名，例如 `"anthropic/claude-sonnet-5-5"`，并在运行 `capsoryn serve` 的终端里设置它的密钥。

启动它。应答会立即返回，智能体在后台工作：

```bash
curl -s http://127.0.0.1:7777/api/capsules/api-demo/run \
  -H 'Content-Type: application/json' -d '{}'
```

查看进展：

```bash
curl -s http://127.0.0.1:7777/api/capsules/api-demo
```

`status` 会从 `created` 变成 `running`，再变成 `completed`。同一份应答里还有任务、模型、当前检查点，以及到目前为止的用量。

## 用 Python 做同样的事

只需要标准库。它创建一个智能体，跟踪到它停止，然后检查它的记录。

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

## 全部调用

请求和应答都是 JSON。以 `/{name}` 开头的路径接在 `/api/capsules` 后面，例如 `/api/capsules/api-demo/run`。

| 调用 | 作用 | 请求内容 |
|---|---|---|
| `GET /api/capsules` | 列出你的智能体 | |
| `POST /api/capsules` | 创建智能体 | `name`、`goal`，可选 `model`、`acceptance` |
| `GET /{name}` | 状态、任务、模型、用量和分支 | |
| `DELETE /{name}` | 删除智能体和它的文件，无法撤销 | |
| `POST /{name}/run` | 启动或继续 | 可选 `sandbox`、`max_steps`；用默认值就发 `{}` |
| `POST /{name}/pause` | 做完当前这一步后停止 | |
| `POST /{name}/restore` | 回到某个检查点 | `checkpoint` |
| `POST /{name}/switch` | 更换模型 | `model` |
| `POST /{name}/fork` | 从某个检查点开出分支 | `checkpoint`、`models`，可选 `run`、`sandbox` |
| `GET /{name}/compare` | 给分支排名 | |
| `POST /{name}/promote` | 采用某个分支 | `branch` |
| `GET /{name}/checkpoints` | 检查点列表 | |
| `GET /{name}/transcript` | 完整对话 | |
| `GET /{name}/events` | 日志。`?after=12` 跳过已有的部分；`?limit=` 默认是 500 | |
| `GET /{name}/stream` | 实时日志 | |
| `GET /{name}/verify` | 检查记录。`?onchain=true` 会同时核对链上凭证 | |

`GET /api/meta` 返回版本和网络。服务运行时，`http://127.0.0.1:7777/docs` 会列出每个调用及其字段，并可以直接试用。

API 不能发布凭证，因为那需要你的签名密钥。请使用 [`capsoryn anchor`](../chain.md)（英文）。

## 实时跟踪

`/stream` 发送[服务器推送事件](https://developer.mozilla.org/docs/Web/API/Server-sent_events)。它先发送已有的日志，然后保持连接：

- `ev`：一条日志，包含 `seq`、`type`、`ts`、`data` 和 `hash`。
- `status`：`status` 和 `running`，在开始时以及任一项变化时发送。

断线后要接着读，加上 `?after=` 和你见过的最后一个 `seq`。加上 `?follow=false` 则只取已有内容，然后结束：

```bash
curl -s 'http://127.0.0.1:7777/api/capsules/api-demo/stream?follow=false'
```

## 出错时

错误以 `{"detail": "..."}` 的形式返回，说明文字是英文，状态码是以下之一：

| 状态码 | 含义 |
|---|---|
| `400` | 请求看得懂，但做不到，例如名称已被占用或检查点不存在 |
| `403` | 请求来自其他网站，或使用了没有告知本服务的名称 |
| `404` | 没有这个名称的智能体 |
| `409` | 现在不行：它已在运行、已经完成，或者你要求暂停时它并没有在运行 |
| `422` | 缺少字段，或字段类型不对 |

## 留在你自己的电脑上

API 没有登录：谁能连上它，谁就能用你的模型密钥运行智能体。它只监听 `127.0.0.1`，并拒绝不是发给这台电脑的请求，所以你浏览的网页无法使用它。请保持这样。要从另一台机器使用，请走 SSH 隧道，不要更改 `--host`。如果必须用另一个名称打开它，用 `--allow-host` 加上那个名称。

[app.capsoryn.xyz](https://app.capsoryn.xyz/?lang=zh) 是给人在浏览器里用的。它目前没有 API 密钥，所以程序应当使用自己电脑上的 API。托管模式的保护措施见[安全模型](../security.md)（英文）。

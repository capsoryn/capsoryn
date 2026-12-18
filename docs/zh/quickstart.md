# 快速上手

你需要 Python 3.11 或更高版本、git 和 Docker。不需要 API 密钥：第一次运行使用脚本模型，免费，而且每次结果相同。

```bash
git clone https://github.com/capsoryn/capsoryn && cd capsoryn
python3 -m venv .venv && . .venv/bin/activate
pip install .
capsoryn doctor
```

`doctor` 应当在沙箱、git 和数据文件夹三项显示 `[ok]`。没有设置的 API 密钥会显示 `warn`，现在不用管它。

## 运行一个智能体

```bash
capsoryn new demo --task examples/add-feature/task.json --script examples/add-feature/fake-script.json
capsoryn run demo
```

智能体会在没有网络的 Docker 沙箱里写出 `calc.py` 和它的测试，然后执行任务的成功检查（`python -m unittest`）。每一步都会留下一个检查点：

```bash
capsoryn checkpoints demo
capsoryn verify demo        # 日志完整
```

## 回到之前

```bash
capsoryn restore demo cp-0002   # 之后的检查点仍保留在历史里
capsoryn resume demo
```

## 让它崩溃

这份示例在运行测试前会等待 5 秒，让你有时间终止它。

```bash
capsoryn new crashy --task examples/add-feature/task.json --script examples/add-feature/slow-script.json
capsoryn run crashy & sleep 3; kill -9 $!
capsoryn resume crashy      # 回滚没做完的那一步，然后继续
```

## 分叉

```bash
capsoryn fork demo --from cp-0002 --models fake:examples/add-feature/fake-script.json,fake:examples/add-feature/fake-script.json --run
capsoryn compare demo
capsoryn promote demo demo.b1
```

## 搬走

```bash
capsoryn export demo -o demo.capsule
capsoryn import demo.capsule --as demo-copy   # 在这台或任何其他机器上
capsoryn show demo-copy
```

## 使用真实模型

密钥只留在你的环境变量里，绝不会写进胶囊。

```bash
export ANTHROPIC_API_KEY=...
capsoryn new real --task examples/add-feature/task.json --model anthropic/claude-sonnet-5-5
capsoryn run real
export OPENAI_API_KEY=...
capsoryn switch real --model openai/gpt-5 && capsoryn resume real
```

凡是 [LiteLLM](https://docs.litellm.ai/docs/providers) 支持的模型都能用。使用 GigaChat（`gigachat/GigaChat-2-Max` 等）时，把 `GIGACHAT_CREDENTIALS` 设为你的授权密钥，把 `GIGACHAT_SCOPE` 设为你账号的 scope。LiteLLM 把 GigaChat 调用的费用记为 0 美元，所以美元预算对它不起作用，起作用的是步数预算。胶囊保存在 `~/.capsoryn`，可以用 `CAPSORYN_HOME` 更改位置。

## 在浏览器里查看

```bash
pip install '.[server]' && capsoryn serve
```

然后运行 [capsoryn-web](https://github.com/capsoryn/capsoryn-web)（`pnpm install && pnpm dev`），打开 http://localhost:3000 。

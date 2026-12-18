"""GigaChat support: credentials, scrubbing, and verified TLS (no network)."""

import json

import pytest

from capsoryn import gateway
from capsoryn.capsule import credentials_for, missing_keys
from capsoryn.gateway import ModelError
from capsoryn.portable import _env_secrets
from capsoryn.redact import redact

FAKE_CRED = "ZmFrZS1jbGllbnQtaWQ6ZmFrZS1jbGllbnQtc2VjcmV0"  # gitleaks:allow (base64 of a fake id:secret)
GIGA_VARS = ("GIGACHAT_CREDENTIALS", "GIGACHAT_API_KEY", "GIGACHAT_ACCESS_TOKEN")


@pytest.fixture
def no_giga_env(monkeypatch):
    for v in (*GIGA_VARS, "CAPSORYN_GIGACHAT_CA"):
        monkeypatch.delenv(v, raising=False)


def test_provider_and_missing_keys(no_giga_env, monkeypatch):
    assert credentials_for("gigachat/GigaChat-2-Max") == ["gigachat"]
    assert missing_keys("gigachat/GigaChat-2-Max") == ["GIGACHAT_CREDENTIALS"]
    for var in GIGA_VARS:
        monkeypatch.setenv(var, FAKE_CRED)
        assert missing_keys("gigachat/GigaChat-2-Pro") == []
        monkeypatch.delenv(var)


def test_credentials_scrubbed(no_giga_env, monkeypatch):
    monkeypatch.setenv("GIGACHAT_CREDENTIALS", FAKE_CRED)
    out = redact(f"key {FAKE_CRED} and Authorization: Basic QUJDREVGR0hJSktMTU5PUFFSU1RVVg==")
    assert FAKE_CRED not in out and "[redacted:GIGACHAT_CREDENTIALS]" in out
    assert "QUJDREVG" not in out and "Basic [redacted]" in out
    assert FAKE_CRED.encode() in _env_secrets()  # export blocks capsules that contain it
    assert redact("a basic test of the parser") == "a basic test of the parser"


def test_pinned_root_ca(no_giga_env, tmp_path, monkeypatch):
    assert gateway.gigachat_ca() == str(gateway.GIGACHAT_ROOT)
    other = tmp_path / "other.pem"
    other.write_text(gateway.GIGACHAT_ROOT.read_text().replace("MIIF", "MIIG", 1))
    monkeypatch.setattr(gateway, "GIGACHAT_ROOT", other)
    with pytest.raises(ModelError, match="pinned"):
        gateway.gigachat_ca()
    monkeypatch.setenv("CAPSORYN_GIGACHAT_CA", str(tmp_path / "missing.pem"))
    with pytest.raises(ModelError, match="not a file"):
        gateway.gigachat_ca()


def test_login_request_verifies(monkeypatch):
    from litellm.llms.custom_httpx import http_handler
    from litellm.llms.gigachat import authenticator

    seen = []
    monkeypatch.setattr(http_handler, "get_httpx_client", lambda params=None: seen.append(params))
    monkeypatch.setattr(authenticator, "_get_http_client", authenticator._get_http_client)
    gateway.secure_gigachat_login("/ca.pem")
    authenticator._get_http_client()
    assert seen == [{"ssl_verify": "/ca.pem"}]


def test_refuses_unknown_login_code(monkeypatch):
    from litellm.llms.gigachat import authenticator

    monkeypatch.delattr(authenticator, "_get_http_client")
    with pytest.raises(ModelError, match="refusing"):
        gateway.secure_gigachat_login("/ca.pem")


def test_chat_call_verifies(no_giga_env, monkeypatch):
    import litellm
    from litellm.llms.gigachat import authenticator

    monkeypatch.setattr(authenticator, "_get_http_client", authenticator._get_http_client)
    calls = []

    def fake_completion(**kw):
        calls.append(kw)
        raise RuntimeError("stop")

    monkeypatch.setattr(litellm, "completion", fake_completion)
    with pytest.raises(ModelError):
        gateway.LiteLLMModel("gigachat/GigaChat-2").complete([], [])
    assert calls[0]["ssl_verify"] == str(gateway.GIGACHAT_ROOT)
    with pytest.raises(ModelError):
        gateway.LiteLLMModel("gpt-5-mini").complete([], [])
    assert "ssl_verify" not in calls[1]  # other providers keep LiteLLM's defaults
    assert calls[1]["timeout"] == gateway.DEFAULT_MODEL_TIMEOUT_S


def test_unescape_gigachat_args():
    fix = gateway.unescape_gigachat_args
    assert fix({"content": "def add(a, b):\\n    return a + b\\n", "path": "calc.py"}) == {
        "content": "def add(a, b):\n    return a + b\n", "path": "calc.py"}
    assert fix({"content": 'print(\\"hi\\")\\n\\tx'})["content"] == 'print("hi")\n\tx'
    assert fix({"content": 'say "hi"\\nbye'})["content"] == 'say "hi"\nbye'  # not valid JSON: plain fallback
    real = {"content": 'line one\nprint("a\\nb")\n', "n": 3}
    assert fix(real) == real  # already multi-line, or not a string: untouched


def test_unescape_gigachat_file_escaped_several_times():
    code = 'import re\n\ndef f(t):\n\treturn re.split(r"\\d", t + "a\\nb")\n'
    sent = code
    for _ in range(3):
        sent = json.dumps(sent)[1:-1]
        assert gateway.unescape_gigachat_args({"content": sent})["content"] == code
    # quotes left unescaped make it invalid JSON; the layers still come off one by one
    assert gateway.unescape_gigachat_args({"content": 'a = "x"\\\\nb = 1'})["content"] == 'a = "x"\nb = 1'
    # a command loses one layer only, so an escape meant for the shell survives
    assert gateway.unescape_gigachat_args({"command": "printf 'a\\\\nb'"})["command"] == "printf 'a\\nb'"


def test_repair_garbled_python():
    def fix(content, path="t.py"):
        return gateway.unescape_gigachat_args({"path": path, "content": content})["content"]

    code = 'import os\n\ndef f(a):\n    """Doc."""\n    return a + "x"\n'
    esc = json.dumps(code)[1:-1]
    twice = json.dumps(esc)[1:-1]
    # all recorded from real runs: the call's own tail, code fences, layers mixed in one file
    assert fix(twice + '",\n    ') == code
    assert fix("```python\\n" + esc + '```\n", path="/workspace/t.py")\n```') == code
    rest = json.dumps(json.dumps(code[11:])[1:-1])[1:-1]
    assert fix("import os\\n\\n" + rest + "\n```\n', path='./t.py'\n)") == code
    assert fix("```python\n" + code + "```") == code
    # valid Python is never touched, and a file that can't be recovered stays as it was sent
    for ok in (code, 'print("""```python\nx = 1\n```""")\n', "s = 'a\\\\nb'\nt = 1\n"):
        assert fix(ok) == ok
    for broken in ("def f(:\n    return 1\n", "print('a\n"):
        assert fix(broken) == broken
    fenced = "```python\n" + code + "```\n"
    assert fix(fenced, "README.md") == fenced  # only Python files can be checked


def test_unwrap_gigachat_file():
    def fix(content, key="content"):
        return gateway.unescape_gigachat_args({key: content})[key]

    # the shape recorded from real GigaChat runs, with its stray comma and real newline
    sent = '"""\\nimport re\\n\\ndef f(t):\\n    return re.sub(r"\\d", "", t)\\n""",\n    '
    assert fix(sent) == 'import re\n\ndef f(t):\n    return re.sub(r"\\d", "", t)\n'
    assert fix("'''\\na = 1\\n'''") == "a = 1\n"
    assert fix('"""\\nprint("a\\\\nb")\\n"""') == 'print("a\\nb")\n'  # an escape inside the code stays one
    doc = '"""\\ndef f():\\n    """Doc."""\\n    return 1\\n""",\n'
    assert fix(doc) == 'def f():\n    """Doc."""\n    return 1\n'
    # real files that look a little like it stay exactly as sent
    for ok in ('"""Docs."""\nprint("a\\nb")\n', '"""Split on \\n."""\n', '"""\nDocs, \\n too.\n"""\n',
               '"""\\n"""\nx = 1\n', 'S = """\\na\\n"""\n'):
        assert fix(ok) == ok
    assert fix(sent, "command") == sent  # only file contents

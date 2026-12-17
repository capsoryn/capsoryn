from capsoryn.redact import redact


def test_env_values_and_patterns(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "abcdefghijklmnop1234")  # gitleaks:allow (fake value)
    out = redact("bad key abcdefghijklmnop1234 and sk-proj-AAAAAAAAAAAAAAAAAAAA and "
                 "Bearer eyJhbGciOiJIUzI1NiJ9.xxxx and 0x" + "a" * 64)
    assert "abcdefghijklmnop1234" not in out and "[redacted:ANTHROPIC_API_KEY]" in out
    assert "sk-proj-AAAA" not in out
    assert "eyJhbGci" not in out and "Bearer [redacted]" in out
    assert "a" * 64 not in out


def test_plain_text_untouched():
    assert redact("exit code: 0\nall good") == "exit code: 0\nall good"

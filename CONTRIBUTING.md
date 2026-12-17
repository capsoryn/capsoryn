# Contributing

1. `python3 -m venv .venv && . .venv/bin/activate && pip install -e '.[dev]'`
2. Make your change with tests. Use the `fake` model, never real API calls in tests.
3. `ruff check . && pytest -q` must pass. Docker tests skip automatically if Docker isn't running, but CI runs them.
4. Changes to the capsule format go to `capsule-spec` first.

By contributing you agree your work is licensed under Apache-2.0.

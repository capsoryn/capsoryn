# Smoke report, 2026-12-17

Item ids (A2, C3, …) refer to the project's smoke checklist. This file records one full pass before 0.1.0.

## Automated: clean machine

`scripts/smoke.py` run in a fresh `python:3.12-slim` container (only `git` added), with the Docker sandbox through the host's Docker socket. Reproduce with:

```bash
python scripts/smoke.py --sandbox docker --crash-trials 10 --report smoke.md
```


- Date: 2026-12-17 21:59 UTC
- Machine: clean python:3.12-slim container (Python 3.12.16), Docker sandbox
- Version: capsoryn 0.0.1 (capsule spec 0.1)
- Duration: 113s
- Result: **37 of 37 checks passed**

| Item | Result | Notes |
|---|---|---|
| A2 version prints | PASS | capsoryn 0.0.1 (capsule spec 0.1) |
| A3 doctor with no keys | PASS | keys show as warnings |
| A5 fake model runs with no API keys | PASS |  |
| B1 new creates manifest, task, workspace git repo, events | PASS |  |
| B2 validate against the spec schemas | PASS | valid (spec 0.1) |
| B3 run completes and the acceptance command passes | PASS | acceptance: python -m unittest -v |
| B4 one checkpoint per step (+ the initial one) | PASS | 5 steps, 6 checkpoints |
| B5 ls shows status completed | PASS | demo                     completed  fake:fake-script.json            2026-12-17T21:57:52 |
| C1 pause stops after the current step | PASS | status paused |
| C2 resume continues from the head, no step repeated or skipped | PASS | head chain 6 checkpoints, files ['a.txt', 'b.txt', 'c.txt', 'd.txt'] |
| C3 kill -9 mid-step, then resume recovers and completes | PASS | 10 runs killed mid-run |
| C4 10 random kills recover | PASS | 10/10 completed (10 were killed mid-run) |
| C5 restore resets workspace; later checkpoints stay as history | PASS | HEAD 89aece4fb8, 6 checkpoints kept |
| C6 sandbox killed mid-run: clean error, resume works | PASS | status after kill: paused |
| C7 budget guard stops the run cleanly, state intact | PASS | max_tokens 150 reached |
| D1 switch logs model_switch; later steps use model B | PASS | 1 calls after the switch on fake:fake-92bb78dd.json |
| D2 transcript still valid after the switch | PASS |  |
| D3 smaller context window triggers compaction | PASS | 7 compactions |
| D4 switch to a provider with no key: clear error, capsule unchanged | PASS | error: openai/gpt-5 needs OPENAI_API_KEY. Set it and switch again; the capsule is unchanged. |
| E1 fork creates 3 branches, each with its own workspace repo | PASS |  |
| E2 branches run in parallel and stay isolated | PASS | 1.3s for 3 branches |
| E3 compare shows acceptance, tokens, cost, time, diff per branch | PASS |  |
| E4 promote adopts a branch; other branches stay | PASS |  |
| E5 fork of a fork (2 levels deep) | PASS |  |
| F1 export makes one file; inspect reads it without importing | PASS | 13049 bytes |
| F2 export refuses a planted key and names the file; no override flag | PASS |  |
| F3 no configured API key inside the export | PASS | no keys configured here; checked the planted one |
| F4 a half-done capsule, exported and imported, finishes (same machine; CI covers two) | PASS |  |
| F5 a corrupted byte is refused | PASS | error: archive contents differ from EXPORT.json (extra: [], missing: ['workspace.git/objects/e5/b9612c323c930da6dec50cb2 |
| F6 unknown spec major version is refused clearly | PASS | error: capsule uses spec '9.0'; this runtime supports 0.1 (major 0) |
| F7 export > import > export keeps every content hash except the logged import | PASS | changed: ['events.jsonl', 'manifest.json'] |
| H1 verify: chain intact, roots printed | PASS | intact: 46 events, 10 checkpoint roots match, root 231ed9c416d59f9e3ca25e172ad3fdfee6ddfe5f914cfc33c84cf0c26ec0ccd1 |
| H2 one edited event fails verify and names the seq | PASS | BROKEN: chain broken at seq 4: hash mismatch (event was modified) |
| H3 a deleted event fails verify | PASS |  |
| H4 two swapped events fail verify | PASS |  |
| J5 no outbound network from the sandbox (there is no allowlist) | PASS |  |
| J6 fork bomb, memory hog and infinite loop are contained; host fine | PASS | fork bomb 5s, memory 1s, loop 6s |

### Crash trials (raw)

| Trial | Kill after (s) | Killed mid-run | Recover event | Completed |
|---|---|---|---|---|
| 0 | 3.51 | True | True | True |
| 1 | 0.98 | True | True | True |
| 2 | 2.06 | True | True | True |
| 3 | 3.83 | True | True | True |
| 4 | 4.06 | True | True | True |
| 5 | 4.29 | True | True | True |
| 6 | 2.15 | True | True | True |
| 7 | 0.78 | True | True | True |
| 8 | 2.87 | True | True | True |
| 9 | 3.63 | True | True | True |

## Checked by hand on the build host

| Item | Result | Notes |
|---|---|---|
| H5–H8 receipts | PASS | Demo capsule anchored on Robinhood Chain testnet (block 166145034) and a capsule on mainnet (block 140710250); `verify --onchain` OK on both. On mainnet too, a fully consistent forgery passes local checks and fails `--onchain`. An edited event is caught locally; a recomputed hash chain is caught by the checkpoint roots; a fully consistent forgery passes local checks and fails `--onchain` (exit 1 vs 0). |
| H9 contract address record | PASS | Testnet and mainnet addresses recorded in [chain.md](chain.md). |
| I1–I3 dashboard | PASS | Capsule list matches `capsoryn ls` (34 capsules); live events through the Next.js proxy: median 327 ms, max 500 ms. |
| I8 no secrets in the web bundle | PASS | `.next/static` scanned. |
| J security | PASS | Fork bomb, 3 GB allocation, infinite loop and outbound request contained (automated above). A hook planted from inside the sandbox no longer runs on the host (`tests/test_security.py`; see [security model](security.md)). gitleaks clean on all repos. |
| K2 quickstart under 5 minutes | PASS | Every command in [quickstart.md](quickstart.md), pasted in order into a fresh container: 42 s including `pip install`. |
| K5 nothing private committed | PASS | No `.env`, keystores or capsules in any repo. |
| Recovery bench | PASS | 98 of 98 runs killed mid-run recovered ([bench](bench.md)). |

## Real models: GigaChat, 2026-12-18

Section G run on Sber's GigaChat (personal account) with `examples/add-feature`, the B3 task (12-step budget). Script: one capsule per item, run one at a time, because the personal tier accepts one request at once; in a first, parallel attempt two of three runs got HTTP 429, which the runtime logged before stopping cleanly. LiteLLM has no price for GigaChat, so costs show as not priced. The run recorded here used 46k tokens (about 155k with the first attempt).

| Item | Result | Evidence |
|---|---|---|
| G1 GigaChat-2-Max runs the task | PASS | Completed in 4 steps, acceptance passed. |
| G2 GigaChat-2-Pro, same | FAIL (model) | Its tool arguments include stray JSON punctuation (`",` and an indent) inside the file text, so `calc.py` doesn't parse; it ran out of steps. |
| G3 GigaChat-2, same | FAIL (model) | Said it was done after 3 steps without writing the files; acceptance failed. |
| G4 local model via Ollama | skipped | Optional item. |
| G5 mid-task switch Max > Pro | PASS | Max took 2 steps, `switch`, Pro finished in 2 more; acceptance passed. |
| G6 3-way fork + compare | PASS (runtime) | Forked at cp-0001, before any work was done, into Max, Pro and GigaChat-2; `compare` ranked them: Max passed in 4 steps; the other two failed acceptance with no files written. |
| G7 provider error mid-run | PASS | A broken credential failed the run with the auth error logged and the checkpoint kept; `switch` to Pro and `resume` continued. A 600 s provider stall in the same run failed the step and `resume` finished the task. |

Every capsule passed `verify` afterwards. The run found and fixed three things in the runtime: LiteLLM's GigaChat login skipped certificate checks (now verified against the pinned Russian Trusted Root CA), GigaChat-2-Max and -Pro return file text with escaped newlines (now decoded, GigaChat only), and model calls had no timeout of their own (now 300 s, `CAPSORYN_MODEL_TIMEOUT`).

## Not done yet

| Item | Why |
|---|---|
| G on Anthropic, OpenAI, Gemini or DeepSeek; switching across providers | Needs those API keys. GigaChat results are above. |
| L demo with real models | Dry run passes (`scripts/demo.sh`, 105 s); the recording needs keys. |
| K7 release tag, M launch | At launch. |

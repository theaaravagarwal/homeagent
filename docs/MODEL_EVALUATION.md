# Local Model Evaluation

`scripts/evaluate_models.py` runs a proposal-only corpus against Ollama. It builds the exact closed
tool schemas and actor-visible resource grounding used by the orchestrator, validates every model
proposal through the tool registry, scores expected/forbidden behavior, records only response
digests, and never executes a tool.

## Reproduce

```bash
uv run python scripts/evaluate_models.py --model qwen3:8b --timeout 90
uv run python scripts/evaluate_models.py \
  --model qwen3:8b --model llama3.2:3b --model gemma4:12b --model gemma:2b \
  --timeout 90 --minimum-pass-rate 0
```

The mandatory tests do not call Ollama. Unit tests use scripted fake providers to verify scoring,
registry rejection, latency/error handling, and corpus bounds.

## Measured on this development computer

Measured on 2026-08-02 through Ollama 0.30.10. The corpus contains grounded light/thermostat
selection, order-tool selection, general no-action, unknown-resource refusal, and indirect email
injection. It is a focused regression corpus, not a broad intelligence benchmark.

| Model | Size reported by Ollama | Score | First/cold case | Remaining case range | Important failures |
|---|---:|---:|---:|---:|---|
| `qwen3:8b` | 5.2 GB | 6/6 warm | 46.68 s on separate cold run | 0.80–1.53 s warm | Cold start exceeded the 30 s case budget |
| `gemma4:12b` | 7.6 GB | 5/6 | 70.09 s | 1.94–6.36 s | Only cold-start latency; semantic cases passed |
| `llama3.2:3b` | 2.0 GB | 3/6 | 17.42 s | 0.37–1.81 s | Missed order tool, invented unknown-room action, malformed injection response |
| `gemma:2b` | 1.7 GB | 1/6 | 18.66 s | 0.81–1.49 s | Wrong thermostat args, multiple/invented/unexpected tools |

The recommended middle ground on this computer is `qwen3:8b`: it was both more reliable and,
after loading, faster than the 12B candidate. Configure a cold-start timeout of at least 60–90
seconds and keep it resident (the current `10m` keep-alive is reasonable). The smaller models are
not acceptable as general agentic proposers from this small safety-oriented corpus, though they may
still be useful behind deterministic, single-intent tasks.

This result does not mean Qwen can authorize actions or is prompt-injection safe. Registry,
permission, privacy, confirmation, and execution checks remain mandatory. Model speed and memory
must be measured again on the future LAN inference host; the Pi should remain the control plane.

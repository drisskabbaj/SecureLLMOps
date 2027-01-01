# Model operations

## Models

| Profile | Model | Download | License |
| --- | --- | --- | --- |
| `local` | `qwen2.5:0.5b` | 0.40 GB | Apache 2.0 |
| `aws` | `qwen2.5:7b` | 4.68 GB | Apache 2.0 |

`evals/thresholds.json` holds the full digest of each model.

## Digest pinning

A model tag can be moved to different content. The manifest behind the tag lists the hash of every layer, so the hash of the manifest identifies the whole model.

The evaluation stops when the model server holds a different digest. Pinning proves that the model is the one that was evaluated. It does not prove that the model is harmless.

## Change the prompt

1. Edit `app/prompts/triage.txt` and raise the version in its first line. The service also reports a hash of the content, so a forgotten version change is still visible.
2. Run `make eval`.
3. Open a pull request with the new scores.

Do not copy evaluation cases into the prompt. A test rejects this.

## Evaluation

`evals/cases.jsonl` contains 40 synthetic log excerpts with a category and a severity. The severity is `high` if something stopped or data was lost, `medium` if something is wrong but still works, and `low` if nothing needs attention.

The runner uses the application's own prompt, request settings, parser and retry. It scores schema validity, category accuracy and severity accuracy. An invalid reply counts as wrong in all three. The result records the commit, prompt version, model digest and a hash of the cases.

Measured on 26 December 2026 with Ollama 0.40.26 on an `m7i-flex.large` instance with 2 vCPUs. Other checks ran at the same time, so the latency is an upper estimate.

| Model | Prompt | Schema | Category | Severity | Latency p50 / p95 |
| --- | --- | --- | --- | --- | --- |
| `qwen2.5:0.5b` | Current | 100% | 80.0% | 50.0% | 2.6 s / 3.8 s |
| `qwen2.5:0.5b` | Degraded | 100% | 27.5% | 45.0% | 3.1 s / 5.0 s |
| `qwen2.5:1.5b` | Current | 100% | 85.0% | 57.5% | 4.6 s / 5.9 s |
| `qwen2.5:1.5b` | Degraded | 100% | 65.0% | 47.5% | 5.1 s / 6.2 s |
| `qwen2.5:7b` | Current | 100% | 95.0% | 95.0% | 19.7 s / 27.1 s |
| `qwen2.5:7b` | Degraded | 100% | 82.5% | 85.0% | 19.8 s / 25.7 s |

The degraded prompt asks for a category and a severity but does not define them.

- Only the 7B model is useful for both fields. It used up to 5.0 GiB of memory.
- The severity of the smaller models is not useful. Always answering `medium` would score 47.5%.
- The 0.5B model is the local default because its category score falls by more than 50 points with the degraded prompt, so the gate can tell the two apart.

## Thresholds

| Profile | Schema | Category | Severity |
| --- | --- | --- | --- |
| `local` | 95% | 70% | 40% |
| `aws` | 95% | 90% | 90% |

Each threshold sits a little below the measured baseline, so that a small variation passes and the degraded prompt fails. A profile without thresholds blocks every release. To measure a new baseline without the gate:

```bash
bash scripts/eval.sh aws --measure --output baseline.json
```

### Limits

- Forty cases are few. One case changes a score by 2.5 points.
- The prompt was improved while looking at these cases, so the scores are optimistic for unseen logs.
- The 7B thresholds are only two cases below the baseline. A smaller loss of quality can pass.
- The summary is checked for form, not for truth.
- Results can differ slightly between CPU types.

## Replace the model

1. Read the new digest with `curl -s https://registry.ollama.ai/v2/library/NAME/manifests/TAG | sha256sum`. Check the license and the size.
2. Update `evals/thresholds.json`.
3. Measure a baseline, set the thresholds and run `make eval`.

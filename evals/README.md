# Evaluation

CareerOS evaluates intelligence components before increasing their complexity. The packaged
skill-extraction golden set covers canonical names, aliases, negative examples, requirement
labels, and section-context behavior.

Run the current baseline:

```bash
careeros evaluate-skills
```

Evaluate another JSON dataset with the same schema:

```bash
careeros evaluate-skills --dataset path/to/examples.json
```

The report includes detection precision, recall, F1, requirement-label accuracy, exact-match
accuracy, and per-example diagnostics. CI tests enforce minimum baseline thresholds. A future
LLM extractor must be compared on this same dataset and must justify any added latency and cost.

## Current baseline

For `rules-v3+2026-09-v2` on the 14-example packaged set:

| Metric | Score |
|---|---:|
| Detection precision | 1.000 |
| Detection recall | 1.000 |
| Detection F1 | 1.000 |
| Requirement accuracy | 1.000 |
| Exact-example accuracy | 1.000 |

Version 3 propagates requirement labels from recognized section headings and resets that context
at boundaries such as `Responsibilities` and `Benefits`. The dataset remains deliberately small;
these scores are regression-baseline results, not a claim of production accuracy. Broader,
human-labeled job descriptions are required before comparing an LLM extractor.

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

For `rules-v2+2026-09-v2` on the 13-example packaged set:

| Metric | Score |
|---|---:|
| Detection precision | 1.000 |
| Detection recall | 1.000 |
| Detection F1 | 1.000 |
| Requirement accuracy | 0.870 |
| Exact-example accuracy | 0.923 |

The remaining recorded failure is section context: isolated skill lines beneath headings such
as `Required qualifications` and `Preferred qualifications` are detected, but the rule-based
extractor currently labels them as merely mentioned. Keeping that failure visible gives the
next extractor a concrete improvement target.

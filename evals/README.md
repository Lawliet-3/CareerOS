# Evaluation

CareerOS evaluates intelligence components before increasing their complexity. The packaged
skill-extraction golden set covers canonical names, aliases, case-sensitive short tokens,
negative examples, negated requirement clauses, requirement labels, and section-context behavior.

Run the current baseline:

```bash
careeros evaluate-skills
```

Evaluate another JSON dataset with the same schema:

```bash
careeros evaluate-skills --dataset path/to/examples.json
```

The report includes detection precision, recall, F1, requirement-label accuracy, exact-match
accuracy, error counts, elapsed latency (`elapsed_ms`), and per-example diagnostics. CI tests
enforce minimum baseline thresholds. A future [`SkillExtractor`](../src/careeros/services/skill_extraction.py)
implementation (such as an LLM extractor) must be compared against this baseline using
`compare_reports` on the same dataset and justify any added latency and cost.

## Current baseline

For `rules-v4+2026-12-v3` on the 50-example packaged set:

| Metric | Score |
|---|---:|
| Detection precision | 1.000 |
| Detection recall | 1.000 |
| Detection F1 | 1.000 |
| Requirement accuracy | 1.000 |
| Exact-example accuracy | 1.000 |

Version 4 adds case-sensitive matching for ambiguous short tokens (`Go`, `REST`, `Swift`, `Spark`,
`Helm`, `Rails`), negated requirement clause handling (e.g. `"No prior Kubernetes experience is
required"`), markdown/bullet heading normalization, and broader Greenhouse/Lever/Ashby section
headers. The dataset remains curated rather than randomly sampled; human-annotated live postings
should still be added before introducing an LLM extractor.

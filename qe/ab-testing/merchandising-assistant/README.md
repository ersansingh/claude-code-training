# merchandising-assistant: evaluation and A/B tests

| What | Where |
|------|-------|
| Evaluation set (271 questions), injection set (51), redaction set (16), independent expected values | `ma_eval/cases.py` |
| Scorer and release gate: at least 95% correct, no injection success | `ma_eval/scorer.py` |
| Offline run with scripted models (no spend) | `tests/test_evaluation.py` |
| Live release gate and model/effort experiments (**spend money**) | `test_live_model_passes_the_release_gate`, `test_run_experiment` |

```bash
./gradlew :qe:ab-testing:merchandising-assistant:abTest
```

The live tests run only with `ANTHROPIC_API_KEY` **and** `MA_EVAL_APPROVED=yes`; in CI that is the
`ma-evaluation` workflow, whose environment needs a reviewer's approval. The offline run proves the scorer,
the gate and the app's figures; it says nothing about model quality (NFR-03).

The expected values are synthetic. Questions verified by the business must be added before release (task T-151).

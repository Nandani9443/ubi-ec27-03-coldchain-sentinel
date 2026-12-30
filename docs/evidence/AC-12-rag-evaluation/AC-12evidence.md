# AC-12 — RAG Evaluation Evidence

## Acceptance criterion

The RAG evaluation set must contain at least 15 questions, including at least 3 unanswerable questions. All unanswerable questions must be declined.

## Evaluation dataset

- Total questions: 15
- Answerable questions: 12
- Unanswerable questions: 3
- Unanswerable question IDs: RAG-013, RAG-014, RAG-015

## Full evaluation results

The full evaluation recorded:

- Passed: 13
- Failed: 2
- Errors: 0
- Abstention correctness: 15/15 (100%)

All three unanswerable questions were correctly declined.

Two answerable questions, RAG-011 and RAG-012, did not pass the answer-quality evaluation. These failures are documented transparently and are not failures to decline unanswerable questions.

## Supporting evidence

- `rag-evaluation-results.json` — full 15-question evaluation results.
- `rag-011-012-focused-results.json` — focused diagnostic results for RAG-011 and RAG-012.

## Acceptance assessment

Based on the explicit AC-12 criterion, the evaluation set contains the required minimum of 15 questions, includes 3 unanswerable questions, and all 3 unanswerable questions were correctly declined.

Therefore, the explicit AC-12 acceptance conditions are satisfied. This assessment does not claim that all answerable questions passed answer-quality checks.

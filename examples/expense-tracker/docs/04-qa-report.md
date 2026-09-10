# QA Report
VERDICT: PASS  (after one heal loop — see below)

## Own tests written
- `tests/qa/test_ac_validation.py` — AC-2.1, AC-2.2, AC-2.3, AC-3.1, AC-3.2, AC-1.3
- `tests/qa/test_ac_queries.py` — AC-4.1, AC-4.2, AC-5.1, AC-5.2, AC-5.3
- `tests/qa/test_ac_totals.py` — AC-6.1, AC-6.2, AC-7.1, AC-7.2
Written from `docs/02-spec.md` only, before reading the developer's tests.

## Test run
- Loop 1: `python -m unittest discover -s tests` -> **17 passed, 2 failed**
  - `test_ac_queries.QaQueries.test_range_is_inclusive_on_both_ends` — AC-5.1:
    `GET /expenses?from=2026-03-01&to=2026-03-31` omitted the expense dated
    `2026-03-31`. Expected 2 rows, got 1. The `to` bound was exclusive.
  - `test_ac_queries.QaQueries.test_from_after_to_returns_empty` — AC-5.2:
    expected `[]`, got HTTP 500 (`sqlite3.OperationalError`).
- Loop 2 (after the developer fixed T3): **19 passed, 0 failed**

## Mutation spot-check
`mutate.py sabotage` flipped `src/store.py:41` — `>=` to `<` in the date-range
filter. Suite failed as it must: caught by
`tests/qa/test_ac_queries.py::test_range_is_inclusive_on_both_ends`. Restored
cleanly (`mutate.py restore`), verified by re-running the suite green.

## Smoke test
- Boot: `python src/app.py` (backgrounded)
- Request: `POST /expenses {"amount": 12.5, "currency": "GBP", "category": "meals", "date": "2026-03-14", "note": "client lunch"}`
- Actual response: `201 {"id": "9f2c1a7b4e5d4c0e9a1b2c3d4e5f6a7b", "amount": 12.5, "currency": "GBP", "category": "meals", "date": "2026-03-14", "note": "client lunch"}`
- Follow-up: `GET /totals` -> `200 {"meals": 12.5}`
- Server shut down.

## Traceability
| FR | AC | Task | Code | Tests |
|----|----|------|------|-------|
| FR-1 | AC-1.1, AC-1.2, AC-1.3 | T2 | `src/app.py`, `src/store.py` | `tests/test_app.py`, `tests/qa/test_ac_validation.py` |
| FR-2 | AC-2.1, AC-2.2, AC-2.3 | T2 | `src/app.py`, `src/store.py` | `tests/test_app.py`, `tests/qa/test_ac_validation.py` |
| FR-3 | AC-3.1, AC-3.2 | T2 | `src/app.py` | `tests/test_app.py`, `tests/qa/test_ac_validation.py` |
| FR-4 | AC-4.1, AC-4.2 | T1, T3 | `src/app.py`, `src/store.py` | `tests/test_expenses_query.py`, `tests/qa/test_ac_queries.py` |
| FR-5 | AC-5.1, AC-5.2, AC-5.3 | T3 | `src/store.py` | `tests/test_expenses_query.py`, `tests/qa/test_ac_queries.py` |
| FR-6 | AC-6.1, AC-6.2 | T4 | `src/store.py` | `tests/test_totals.py`, `tests/qa/test_ac_totals.py` |
| FR-7 | AC-7.1, AC-7.2 | T1, T4 | `src/store.py` | `tests/test_app.py`, `tests/qa/test_ac_totals.py` |
Every FR resolves end to end. No unresolved requirements.

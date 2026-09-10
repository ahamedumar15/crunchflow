# Tasks: Expense Tracker API

## T1: Walking skeleton — server boots, database initialises
- **Covers:** FR-7
- **Description:** Create the SQLite store with schema-on-first-boot and an HTTP
  server that answers `GET /expenses` with `[]`. This is the skeleton every later
  task hangs off, and it makes the smoke test possible from the start.
- **Test criteria:** AC-7.2, AC-4.2
- **Allowed files:** `src/app.py`, `src/store.py`, `tests/test_app.py`

## T2: Record an expense
- **Covers:** FR-1, FR-2, FR-3
- **Description:** `POST /expenses` validates the body, stores the row, returns
  201 with the generated id. Validation covers missing fields, non-positive or
  non-numeric amounts, unknown categories (case-insensitive), and bad dates.
- **Test criteria:** AC-1.1, AC-1.2, AC-1.3, AC-2.1, AC-2.2, AC-2.3, AC-3.1, AC-3.2
- **Allowed files:** `src/app.py`, `src/store.py`, `tests/test_app.py`

## T3: List and filter expenses
- **Covers:** FR-4, FR-5
- **Description:** `GET /expenses` returns rows newest-date-first, with optional
  inclusive `from`/`to` bounds and a 400 for a malformed bound.
- **Test criteria:** AC-4.1, AC-5.1, AC-5.2, AC-5.3
- **Allowed files:** `src/app.py`, `src/store.py`, `tests/test_expenses_query.py`

## T4: Totals per category
- **Covers:** FR-6
- **Description:** `GET /totals` sums per category in SQL (`GROUP BY`), honouring
  the same optional date range. Persistence across restart is asserted here too.
- **Test criteria:** AC-6.1, AC-6.2, AC-7.1
- **Allowed files:** `src/app.py`, `src/store.py`, `tests/test_totals.py`

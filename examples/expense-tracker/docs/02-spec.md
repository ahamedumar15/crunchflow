# Spec: Expense Tracker API
SPEC SCORE: 9/10   (see Scoring notes)
Base design: simplicity — merged with: Scalability's SQLite storage, its
`amount > 0` CHECK constraint, and its SQL `GROUP BY` for totals.

## Stack
Python 3.9+, stdlib only: `http.server` (transport), `sqlite3` (storage),
`unittest` (tests). No third-party packages, so `pip install` never fails.

## Components
- `src/app.py` — HTTP routing and request/response handling only.
- `src/store.py` — every statement that touches SQLite; creates the schema on
  first boot; exposes `add`, `list_range`, `totals`.
- `tests/test_app.py` — the developer's tests.

## Data model
`expenses` table:
- `id TEXT PRIMARY KEY` (uuid4 hex)
- `amount REAL NOT NULL CHECK(amount > 0)`
- `currency TEXT NOT NULL` (3 letters, uppercased on write)
- `category TEXT NOT NULL` (one of: `travel`, `meals`, `software`, `hardware`, `other`)
- `date TEXT NOT NULL` (ISO-8601 `YYYY-MM-DD`)
- `note TEXT` (may be empty)
Index: `idx_expenses_date ON expenses(date)`.

## Interface
**POST /expenses** — body: JSON object with `amount`, `currency`, `category`, `date`, `note?`.
- 201 -> the stored expense including `id`.
- 400 `{"error":"bad_json"}` — body is not a JSON object.
- 400 `{"error":"field_missing","field":"<name>"}` — a required field is absent.
- 400 `{"error":"amount_not_positive"}` — `amount` is 0, negative, or not a number.
- 400 `{"error":"unknown_category"}` — category is not in the allowed set (matched case-insensitively).
- 400 `{"error":"bad_date"}` — `date` is not `YYYY-MM-DD`.

**GET /expenses?from=&to=** — 200 -> JSON list, newest `date` first; `[]` when nothing matches.
Both bounds inclusive and optional. 400 `{"error":"bad_date"}` for a malformed bound.

**GET /totals?from=&to=** — 200 -> `{"<category>": <sum>}` for categories present in
the range; `{}` when the range is empty. Same date errors as above.

Unknown path -> 404 `{"error":"not_found"}`. Unknown method -> 405 `{"error":"method_not_allowed"}`.

## How to run
- Boot: `python src/app.py`  (listens on `127.0.0.1:8000`, database at `data/expenses.db`)
- Tests: `python -m unittest discover -s tests`

## Acceptance criteria
- **FR-1** AC-1.1 `POST /expenses` with a valid body returns 201 and a non-empty `id`.
  AC-1.2 the same expense then appears in `GET /expenses`. AC-1.3 (edge) `note` may be omitted and comes back as `""`.
- **FR-2** AC-2.1 `amount: 0` -> 400 `amount_not_positive`. AC-2.2 (edge) `amount: -5` -> 400. AC-2.3 (edge) `amount: "ten"` -> 400.
- **FR-3** AC-3.1 `category: "yacht"` -> 400 `unknown_category`. AC-3.2 (edge) `category: "TRAVEL"` is accepted and stored as `travel`.
- **FR-4** AC-4.1 two expenses come back newest-date-first. AC-4.2 (edge) an empty database returns `[]`, not 404.
- **FR-5** AC-5.1 a range including only one of two expenses returns exactly that one; both bounds inclusive.
  AC-5.2 (edge) `from` later than `to` returns `[]`. AC-5.3 (edge) `from=2026-13-01` -> 400 `bad_date`.
- **FR-6** AC-6.1 totals sum per category across multiple expenses. AC-6.2 (edge) an empty range returns `{}`.
- **FR-7** AC-7.1 expenses posted before a restart are returned after it. AC-7.2 (edge) a missing database file is created with the schema on boot.

## Non-goals (restated — scope is fenced)
No authentication or users. No currency conversion. No web UI, receipts, or exports.
No pagination.

## Scoring notes
- **speed** 7/10 — fastest to demo, but the whole-file JSON rewrite made FR-7 fragile and had no storage-level guard for FR-2.
- **simplicity** 8/10 — clearest module split and the most consistent error shape; won as the base.
- **scalability** 8/10 — best data model; its CHECK constraint and `GROUP BY` were grafted in.
- Lost point: check 10 (length) — this spec is ~60 lines of criteria; acceptable, but it is the longest thing a human reads at the gate.

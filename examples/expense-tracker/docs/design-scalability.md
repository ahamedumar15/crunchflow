# Design (lens: scalability)

**Lens statement.** Same behaviour, but the seams are where they would need to
be if this outgrew one freelancer: storage behind an interface, validation
separate from transport, totals computed by the storage layer.

**Stack.** Python stdlib HTTP, **SQLite** (`sqlite3`, stdlib) instead of a JSON
file, `unittest`. SQLite costs nothing and removes the whole-file rewrite.

**Components.** `src/app.py` (transport), `src/validate.py` (rules), `src/store.py`
(a `Store` protocol with a `SqliteStore` implementation), `src/schema.sql`.

**Data model.** `expenses(id TEXT PK, amount REAL NOT NULL CHECK(amount > 0),
currency TEXT NOT NULL, category TEXT NOT NULL, date TEXT NOT NULL, note TEXT)`,
index on `date`. The CHECK constraint makes FR-2 true at two layers.

**Interface.** As the brief requires; `GET /totals` is a `GROUP BY category` so
the sum never loads every row into Python.

**How to run.** Boot: `python src/app.py`. Tests: `python -m unittest discover -s tests`.

**Acceptance criteria.** As the other designs, plus AC-7.2 the schema is created
on first boot if the database file is absent, and AC-6.3 totals are computed in
SQL (verified by asserting the query, not the Python).

**Trade-offs.** Four modules instead of two; a schema file to keep in sync; more
concepts for a junior on day one. Buys correctness at the storage layer and
range queries that stay fast.

# Design (lens: simplicity)

**Lens statement.** Fewest concepts a junior could hold in their head: two
modules, one storage function pair, no classes where a dict will do.

**Stack.** Python stdlib `http.server`, JSON file storage, `unittest`. Chosen
because a reader needs no docs beyond the standard library reference.

**Components.** `src/app.py` — HTTP layer only. `src/store.py` — the only code
that touches disk. Nothing else. Validation lives beside the handler that needs it.

**Data model.** One entity, flat, no relations: `id, amount, currency, category, date, note`.
Categories are a hardcoded tuple — a table would be a second concept for no gain.

**Interface.** Identical to the speed design (the brief fixes it), with every
error case returning the same shape: `{"error": "<code>"}` and an HTTP 400.

**How to run.** Boot: `python src/app.py`. Tests: `python -m unittest discover -s tests`.

**Acceptance criteria.** As the speed design, plus AC-2.3 a missing `amount`
field -> 400 `field_missing`, and AC-3.2 category matching is case-insensitive.

**Trade-offs.** Rewriting the whole JSON file on every write; no indexes, so
range queries are a linear scan; no abstraction over storage, so swapping to
SQLite later means editing `store.py` (about 30 lines).

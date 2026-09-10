# Design (lens: speed)

**Lens statement.** Everything here is chosen to be demoable today: one file,
one dependency-free server, JSON on disk. Nothing that needs a migration, a
container, or a second terminal.

**Stack.** Python `http.server` + `json` (stdlib), storage in `data/expenses.json`,
tests with `unittest`. No framework: FastAPI would be nicer and costs a pip install.

**Components.** `app.py` (routing + handlers), `store.py` (load/save/append).

**Data model.** Expense: `id:str(uuid4)`, `amount:float`, `currency:str(3)`,
`category:str`, `date:str(ISO-8601)`, `note:str`.

**Interface.** `POST /expenses` -> 201 + expense | 400 `{"error":"amount_not_positive"|"unknown_category"|"bad_json"}`;
`GET /expenses[?from&to]` -> 200 list; `GET /totals[?from&to]` -> 200 `{category: sum}`.

**How to run.** Boot: `python src/app.py`. Tests: `python -m unittest discover -s tests`.

**Acceptance criteria.** AC-1.1 posted expense returns 201 with an id; AC-1.2 the
expense is readable afterwards; AC-2.1 amount `0` -> 400; AC-2.2 amount `-5` -> 400;
AC-3.1 category `"yacht"` -> 400; AC-4.1 list is newest-first; AC-4.2 empty store -> `[]`;
AC-5.1 range filter is inclusive on both ends; AC-5.2 `from` after `to` -> `[]`;
AC-6.1 totals sum per category; AC-6.2 totals over an empty range -> `{}`;
AC-7.1 restarting the process preserves stored expenses.

**Trade-offs.** No schema validation library (hand-rolled checks); a whole-file
rewrite per append (fine at this scale, wrong at 10k rows); no concurrency safety.

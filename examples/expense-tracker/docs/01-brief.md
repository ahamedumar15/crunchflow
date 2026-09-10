# Brief: Expense Tracker API

## Problem
A freelancer records expenses in a spreadsheet and loses track of what is
claimable per client. They need a small HTTP API they can post expenses to and
query totals from, with no account system and no hosting bill.

## Users
- **Freelancer (primary)** — records an expense in seconds, asks for a total.
- **Their accountant (secondary)** — pulls every expense for a date range once
  a quarter and expects the numbers to add up.

## Functional requirements
1. **FR-1:** `POST /expenses` stores an expense (amount, currency, category, date, note) and returns it with a generated id.
2. **FR-2:** `POST /expenses` rejects a non-positive amount with HTTP 400 and a machine-readable error code.
3. **FR-3:** `POST /expenses` rejects an unknown category with HTTP 400.
4. **FR-4:** `GET /expenses` lists stored expenses, newest first.
5. **FR-5:** `GET /expenses?from=&to=` filters by inclusive date range.
6. **FR-6:** `GET /totals` returns the sum per category over an optional date range.
7. **FR-7:** Data survives a process restart.

## Non-goals
- No authentication, users, or multi-tenancy.
- No currency conversion (amounts are stored in the currency given).
- No web UI, no receipt uploads, no reporting exports.
- No pagination (a freelancer's expense count fits in one response).

## Constraints
Python 3.9+, standard library only where practical, single-file storage.
Runtime: one process, one command to boot. (assumed — the user said "you decide")

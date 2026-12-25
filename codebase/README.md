# SetuForge — Supply-Chain Recovery (capstone MVP)

An internal operations product: investigate the tariff incident, trace exposed customer orders, propose and **independently validate** a procurement recovery plan, obtain **authorized approval** (atomic, idempotent, revalidated), record it durably, notify, and answer grounded questions through an assistant.
Business clock = snapshot **2026-11-02 09:00 IST** (never the machine date). LLM explains; **code computes, validates and commits**.

## Run it (clean checkout, Python 3.13)
```
python -m venv .venv && .venv\Scripts\activate          # optional, recommended
python -m pip install -r requirements.txt              # pinned versions
python -m pytest -q                                    # 71 tests: engine, validator, planner, workflow, assistant, API
python harness/scenarios.py                            # SC01-SC20 on fresh snapshot copies -> evidence/scenario_results.csv + trace.jsonl
run.cmd local                                          # Command Prompt: app on http://127.0.0.1:8000 (local SQLite, demo logins)
```
Other launchers: `run.cmd` (uses `.env` if present), `run.cmd 8010` (other port), or PowerShell `powershell -ExecutionPolicy Bypass -File run.ps1 [-Local]`.
Direct command: `python -m uvicorn app.api:app --host 127.0.0.1 --port 8000` (add `--env-file .env` for live mode).
Copy `.env.example` to `.env` only if you want live mode; the submitted ZIP contains no secrets.
Local mode needs nothing else: SQLite (`runtime/setuforge.db`, created from the untouched `seed/` snapshot), demo users
`analyst@/approver@/viewer@setuforge.demo` with password `<role>-demo`, fixture notification outbox, deterministic assistant router.
Every mode is **labelled in the UI header** (LOCAL_SQLITE vs SUPABASE_POSTGRES, FIXTURE vs LIVE, FIXTURE_ROUTER vs LLM).

## Going live (the two required live capabilities + the model)
| Capability | Set in `.env` | Notes |
|---|---|---|
| Hosted durable data + auth (Supabase) | `DATABASE_URL`, `SUPABASE_URL`, `SUPABASE_ANON_KEY`, `AUTH_MODE=supabase` | run `python scripts/load_supabase.py --reset` once (tables, data, RLS). Create users in Supabase Auth and set `app_metadata.role` = analyst/approver/viewer. Use the direct or **session-pooler** connection string (approval uses an advisory lock) |
| Notification (Resend email) | `RESEND_API_KEY`, `NOTIFY_FROM`, `NOTIFY_RECIPIENTS=alias=opted.in@address` | recipients are aliases; real addresses come only from env; `.test`/example.com are refused before any provider call |
| LLM assistant | `OPENAI_API_KEY` (`OPENAI_MODEL`) or `ANTHROPIC_API_KEY` (`ANTHROPIC_MODEL`) | otherwise the deterministic router answers and says so; token usage is recorded in `model_usage` |

## Layout
| Path | Role |
|---|---|
| `setuforge/calc.py` | deterministic core: demand, deadlines, per-deadline coverage, units/FX, tariff by import date, landed cost, baselines |
| `setuforge/validator.py` | independent validator (own coverage algorithm; every rule with reason + source ID; INVALID/ESCALATE/PARTIAL/VALID) |
| `setuforge/planner.py` | cheapest-first heuristic + OR-Tools CP-SAT (honest OPTIMAL/FEASIBLE/INFEASIBLE/TIMEOUT; reports shortage) |
| `setuforge/workflow.py` | plan versions, approve/reject (locked transaction, revalidation, reservations, idempotency), evidence claims, notification outbox |
| `setuforge/store.py` | SQLite + Postgres backends, app-state schema, audit trace |
| `setuforge/auth.py` | local demo auth or Supabase JWT verification (JWKS/HS256); roles from verified token only |
| `integrations/` | notification providers (Resend live / fixture), supplier API read client with bounded retries |
| `assistant/` | tool layer (no approve/reserve/notify tools), OpenAI or Claude tool-use loop, deterministic router |
| `app/` | FastAPI backend + single-page workspace (light theme) + assistant panel |
| `harness/scenarios.py` | all 20 scenarios, expected vs actual |
| `supabase/rls.sql`, `scripts/load_supabase.py` | hosted schema + RLS |
| `seed/` | untouched supplied snapshot, scenarios, documents, pack utilities |
| `scripts/` | Supabase load/verify, demo reset, audit queries, evidence export, `make_submission_zip.py` (builds the ZIP and scans for secrets) |

## Status
All 71 automated tests and all 20 scenario checks pass locally against SQLite with fixtures, and also from a clean install of the submission ZIP in a new virtual environment. Verified on Supabase: database workflow, three role logins, restart persistence. Real LLM calls verified with OpenAI `gpt-4o-mini`. Pending evidence: live Resend receipt and recipient view, cost ledgers.

## Building the submission ZIP
```
python scripts/make_submission_zip.py --team "Your Team" --pdf path\to\approach_and_results.pdf
```
Writes `dist/<Team>_SetuForge_Submission.zip` in the layout the checklist requires (`product.md`, `architecture.md`, `codebase/`, `evidence/`, the PDF). It leaves out `.env`, `runtime/` and caches, and refuses to build if it finds a key, token, database password or any value copied from your `.env`.

## Third-party software and reuse
Dependencies and licences are listed beside each pin in `requirements.txt`. `seed/` is the supplied student pack data and utilities, used unmodified. All other source in this folder was written for this project; no third-party source code is copied in. The assistant's system prompt (`SYSTEM` in `assistant/engine.py`) and tool descriptions (`assistant/tools.py`) are the versioned prompts.

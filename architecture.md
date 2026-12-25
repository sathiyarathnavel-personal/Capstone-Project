# SetuForge Recovery Workspace — Implemented architecture
Team: TEAM_NAME (replace before submission) | Code revision: no version control; snapshot of `codebase/` as of 19 Dec 2026 | Updated: 22 Dec 2026

This document describes what exists in `codebase/`, not a target design. Where something is implemented but its live evidence is not yet captured, it says so.

## 1. Architecture and decisions

**Principle:** the language model explains and routes; deterministic code calculates, validates and commits. The assistant is given tools that can read, propose and record evidence, and **no tool that can approve, reserve stock/capacity, notify or change limits**. Those are human-only actions behind backend role checks.

```mermaid
flowchart TD
  UI["Workspace UI + chat (app/static/index.html)"] -->|"Bearer JWT"| API["FastAPI (app/api.py)"]
  API --> AUTH["auth.py: verify token, role"]
  API --> WF["workflow.py: propose / approve / reject / claims / outbox"]
  API --> AS["assistant/engine.py"]
  AS --> TOOLS["assistant/tools.py (12 tools, no write-authority tools)"]
  AS -.->|"LLM mode"| LLM["OpenAI or Claude API (tool loop)"]
  TOOLS --> WF
  TOOLS --> RAG["rag.py: TF-IDF over documents"]
  WF --> PLAN["planner.py: heuristic + OR-Tools CP-SAT"]
  WF --> VAL["validator.py: independent checks"]
  PLAN --> CALC["calc.py: demand, coverage, FX, tariff, cost"]
  VAL --> CALC
  WF --> STORE["store.py"]
  STORE --> DB[("SQLite (local) or Supabase Postgres")]
  API --> NOTIFY["integrations/notify.py"]
  NOTIFY -->|"Idempotency-Key"| PROV["Resend (live) or fixture outbox"]
  API --> SUP["integrations/supplier_api.py (bounded retries)"]
  SUP --> MOCK["supplied mock supplier API"]
```

| Component | Code | Why this shape |
|---|---|---|
| Deterministic core | `setuforge/calc.py` | Pure functions over an immutable snapshot; reproducible numbers; no clock access |
| Independent validator | `setuforge/validator.py` | Separate module with its own coverage algorithm so it can catch planner mistakes |
| Planner | `setuforge/planner.py` | Cheapest-first heuristic (baseline/alternative) and a CP-SAT optimiser |
| Workflow | `setuforge/workflow.py` | The only place that mutates plans, approvals, reservations, claims and the outbox |
| Store | `setuforge/store.py` | One interface over SQLite and Postgres so tests run offline and production uses Supabase |
| Auth | `setuforge/auth.py` | Local demo tokens, or Supabase JWTs verified against the project's public key |
| API/UI | `app/api.py`, `app/static/index.html` | FastAPI + a dependency-free single page; no Node toolchain needed |
| Assistant | `assistant/` | Tool layer, deterministic router, Claude tool-use loop |
| Providers | `integrations/` | Resend email and fixture sender; supplier-API read client |
| Harness | `harness/scenarios.py` | Runs SC01–SC20 against fresh snapshot copies |

**Proportionality:** a single coordinating assistant with tools, a deterministic workflow, and one optimiser. Multiple agents were not added because the responsibilities (retrieve, plan, validate, explain) are already separated as code modules and no measured benefit would justify more model calls. A graph database was not used; the dependencies are expressed by SQL joins.

## 2. Data model and provenance

**Seed tables** (24, 3,190 rows) are imported unchanged from the supplied snapshot (`seed/setuforge_operations.db`), and `scripts/load_supabase.py` copies them to Postgres with primary keys and the two views. The application's twenty `calc.TABLES` are loaded each time a snapshot is built.

**Business clock:** `metadata.snapshot` = 2026-11-02T09:00+05:30. All business logic uses `Snapshot.today`; wall-clock time is used only for audit timestamps.

**Application state tables** (created by `Store.init_schema`):

| Table | Purpose | Key constraints |
|---|---|---|
| `plans` | Versioned proposals: allocations, full validation result, parameters, `snapshot_version`, authority limit, status, creator, decision fields | PK `plan_id`; version increments per incident |
| `approvals` | One row per accepted approval request with the original result | `idempotency_key` UNIQUE |
| `reservations` | `SUPPLIER_CAPACITY` holds per approved plan | PK `res_id` |
| `notifications` | Outbox: recipient **alias**, status, attempts, provider mode and request ID, last error | `idempotency_key` UNIQUE |
| `evidence_claims` | User-reported evidence: kind, scope (supplier/component/plant), reporter, status | status `USER_REPORTED_PENDING_CONFIRMATION` |
| `chat_messages` | Conversation history for context | — |
| `trace_events` | Audit: actor, kind, name, input/output (truncated), outcome (`OK`/`BLOCKED`/`ERROR`/`REPLAY`), ms | — |
| `model_usage` | Mode, model, tokens (input/output/cache), latency, tool calls, ok/error | — |
| `settings` | Authority limit override | — |

```mermaid
erDiagram
  PRODUCTS ||--o{ BOM : needs
  COMPONENTS ||--o{ BOM : used_in
  SALES_ORDERS ||--|| SALES_ORDER_LINES : has
  PLANTS ||--o{ SALES_ORDERS : builds
  SUPPLIERS ||--o{ SUPPLIER_OFFERS : quotes
  COMPONENTS ||--o{ SUPPLIER_OFFERS : supplies
  SUPPLIERS ||--|| SUPPLIER_CAPACITY : "one shared pool"
  SUPPLIERS ||--o{ QUALIFICATIONS : "approved for plant+component"
  TARIFF_POLICIES ||--o{ DISRUPTIONS : scopes
  DISRUPTIONS ||--o{ PLANS : "incident EVT001"
  PLANS ||--o{ RESERVATIONS : "created on approval"
  PLANS ||--o{ APPROVALS : decided_by
  PLANS ||--o{ NOTIFICATIONS : announces
```

**Snapshot version:** `Snapshot.version()` is a SHA-256 (first 16 hex) over the rows a plan depends on: orders, order lines, inventory, inbound, supplier capacity, offers, qualifications, suppliers, FX and tariff policies. It is stored on each plan and recomputed at approval. Reservations are deliberately *not* part of it; they are applied separately during revalidation.

**Evidence IDs and precedence:** every validator check carries a `source` (offer, qualification, capacity, policy or document ID). Documents carry `source_type` and `trusted_for` from `documents`; retrieval marks `APPROVED_*` as trusted and everything else (supplier messages) as untrusted.

## 3. Read and write flows

**Investigation (read, pure):** `GET /api/incident` → `Store.tx()` builds a `Snapshot` → `calc.impact`: `demand_lines` (open orders × BOM, deadline = due − production days) → `coverage` (stock + confirmed inbound allocated once, earliest deadline first) → shortages per plant/component. No writes.

**Question (read; may propose):** `POST /api/chat` → `assistant.engine.chat` → engine (LLM or router) → `Tools.call(name, args)` → for reads, calc/validator/rag; for proposals, `workflow.propose`. Each tool call writes a `trace_events` row. The reply, tokens, latency and mode are saved.

**Proposal (durable mutation):** `workflow.propose` (analyst+): inside one transaction read snapshot + reservations + authority limit → add exclusions from active user claims → run the planner → run the validator on the result → store a new plan version. A valid plan is `PROPOSED`; `INVALID` becomes `REJECTED`; over-limit is `ESCALATE`; partially covered is `PARTIAL`; empty-with-uncovered is `NO_FEASIBLE_PLAN`. Open plans are marked `SUPERSEDED` unless the new plan is `REJECTED` (an invalid demo plan must not displace a usable one). A *what-if* runs the same pipeline but stores nothing.

**Approval (durable mutation), traced step by step** (`workflow.approve`):
1. `require(approver)`; reject a missing idempotency key.
2. Open a write transaction **with the global commit lock** (see §6).
3. If the idempotency key exists: same plan → return the stored result with `replayed: true`; different plan → refuse.
4. Load the plan; refuse if the version differs from the request, if the plan is already approved (returns replay), if the incident already has an approved plan, or if the status is not `PROPOSED`.
5. Rebuild the snapshot, read current reservations, re-run the validator with the live reservations and limit.
6. If `snapshot_version` changed **or** the revalidated status is not `VALID` → set the plan `STALE` with the reason, write a `BLOCKED` trace, and return `STALE_PLAN` plus the new validation. Nothing is reserved.
7. Otherwise insert one `reservations` row per supplier (summed over offers/modes), set the plan `APPROVED` with `decided_by/at`, insert the `approvals` row containing the result, write an `OK` trace, commit.
8. The API then enqueues a notification (`PENDING`) in a second transaction.

**Notification (durable mutation + external call):** `notify.process_pending` reads `PENDING`/`FAILED` rows with attempts below 5, calls the provider **outside** any database transaction using the row's stable idempotency key, then records `ACCEPTED`, `FAILED` or `FAILED_FINAL` with provider mode, request ID and error. It never touches approvals or reservations.

## 4. Calculation and validation boundary

**Deterministic formulae** (`calc.py`):
- Need = order qty × `pieces_per_product`; deadline = due − `production_days`.
- Free stock = max(0, on-hand − reserved elsewhere − quarantine).
- Coverage: for each plant/component, orders sorted by (deadline, id); lots = stock (available now) + CONFIRMED inbound (available at arrival); an order may use a lot only if the lot's availability ≤ its deadline; each lot piece is used once. Because eligible-lot sets are nested by deadline, earliest-deadline-first is exact.
- Price/pc = quote ÷ pieces per quote unit × FX (blocked if no FX valid on the snapshot date). Tariff = price × rate (matched by origin, plant country, HS and **import date**; freight excluded; none → 0). Landed = price + freight + tariff.
- Baselines: incumbent = lowest-ID REGULAR offer from the policy's origin country; buy quantity rounded up to its multiple/MOQ; pre-event at 0% tariff, disruption at the offer's applicable rate.
- Offer blockers: inactive supplier, expired quote, no APPROVED qualification valid on arrival, unusable FX/units, stale capacity (>7 days).

**Planner strategy** (`planner.py`):
- *Heuristic:* offers sorted by landed cost; each covers the latest-deadline shortages it can reach in time; rounded to multiples within cap and pool; skipped if below MOQ.
- *CP-SAT optimiser:* integer variables = order-multiple units per offer; binary "use" variable linking MOQ; per-supplier pool constraint across all offers; per plant/component, one constraint per distinct deadline requiring cumulative supply with arrival ≤ deadline (plus slack for uncovered pieces) to cover cumulative shortfall (Hall's condition for nested deadlines). Objective = landed cost in paise + ₹10,000 per uncovered piece, so shortage appears only when full cover is impossible. One worker and a fixed seed make it deterministic; time limit 10 s. Reported status is `OPTIMAL`, `FEASIBLE`, `INFEASIBLE` or `TIMEOUT`; the heuristic is labelled `FEASIBLE_HEURISTIC` with no optimality claim.
- On the base data both reach ₹43,73,000. The tests only assert "optimiser ≤ heuristic"; a case where the optimiser wins strictly has not been constructed.

**Independent validator** (`validator.py`): re-derives costs from raw rows and checks, per plan: non-negative integer quantities; duplicate rows of one offer treated as one purchase; offer exists and is in scope; blockers above; MOQ and multiple; offer cap; supplier pool against capacity minus reservations (and capacity freshness); coverage by a **prefix-deficiency** computation (max over deadlines of cumulative need − timely supply) — a different algorithm from the greedy coverage; overbuy; baselines; authority. Output status: `INVALID` (any hard rule) > `ESCALATE` (over limit) > `PARTIAL` (uncovered) > `VALID`.

**What the model can and cannot do:** it may choose which tool to call and phrase explanations. It cannot set a number (every figure in a reply is from a tool result; the prompt forbids computing), cannot approve/reserve/notify (no such tool exists; an unknown tool name is rejected and traced), cannot read secrets (never placed in prompts), and cannot change data except through `propose_plan`, `evaluate_allocations` and `record_evidence`, all of which re-enter `workflow` and its role checks and validator.

## 5. Workflow and recovery

```mermaid
stateDiagram-v2
  [*] --> PROPOSED: valid plan
  [*] --> REJECTED: invalid
  [*] --> ESCALATE: over authority limit
  [*] --> PARTIAL: some demand uncovered
  [*] --> NO_FEASIBLE_PLAN
  PROPOSED --> APPROVED: approve (revalidated, locked)
  PROPOSED --> STALE: data changed / revalidation not VALID
  PROPOSED --> REJECTED: approver rejects
  PROPOSED --> SUPERSEDED: newer plan version
  ESCALATE --> SUPERSEDED
  PARTIAL --> SUPERSEDED
  NO_FEASIBLE_PLAN --> SUPERSEDED
  APPROVED --> [*]
```
Notification: `PENDING → FAILED → … → ACCEPTED` or `FAILED_FINAL` (after 5 attempts or a non-retryable error such as a non-allowlisted alias).

- **Crash recovery:** all state is in the database; approval is one transaction (a crash before commit leaves nothing reserved). Replaying the same key returns the stored result. Pending/failed notifications are picked up by the next `process` call. Persistence of an approved decision across an app restart was verified on Supabase (`evidence/live_integration_receipts/supabase_auth_persistence.json`).
- **Stale data:** `snapshot_version` mismatch or a failing revalidation blocks the commit and marks the plan `STALE`; the user re-proposes (SC17).
- **Blocked/no-plan:** shown as first-class statuses with reasons, never as errors.
- **Bounded retries:** supplier reads ≤3 attempts honouring `Retry-After` (capped at 10 s); notifications ≤5; model loop ≤6 tool rounds; reply cap 8,000 tokens, truncated or refused replies are never executed; global model budget (default 300 calls). Writes are never replayed blindly: notification retries reuse one idempotency key.

## 6. Authorization, concurrency and idempotency

- **Identity:** `Authorization: Bearer <JWT>`. `auth.verify` accepts (a) local HS256 tokens signed with `APP_SECRET`, or (b) Supabase tokens verified through the project's JWKS (ES256) or a configured HS256 secret, with audience `authenticated`. Role = `app_metadata.role` ∈ {viewer, analyst, approver}; anything else is viewer. User-editable metadata is never used.
- **Permissions:** `workflow.require(actor, minimum, action)` precedes every write; a refusal writes a `BLOCKED` trace and the API returns 403. Rank: viewer < analyst < approver.
- **Authority limit:** stored in `settings` (default ₹6,00,000), changeable only by an approver, evaluated by the validator at proposal and again at approval.
- **Concurrency:** approval, rejection and enqueue run with a global commit lock — SQLite `BEGIN IMMEDIATE`; Postgres `pg_advisory_xact_lock(727001)` (so the Supabase **session pooler or direct** connection must be used; transaction pooling would break session semantics). Inside the lock the validator sees every previously committed reservation, so two plans cannot together exceed a supplier pool.
- **Invariants enforced:** at most one `APPROVED` plan per incident; one `approvals` row per idempotency key (unique); reservations only created in the same transaction that sets `APPROVED`; a failed/stale/rejected plan creates none.
- **Idempotency:** approval key replays; a key reused for another plan is refused; notification key is unique in the outbox and forwarded to the provider (`Idempotency-Key` header for Resend).
- **Evidence:** 6 parallel approvals (3 sharing a key) → exactly 1 fresh commit, 1 approval row, 4 reservations, verified on SQLite (SC16, `tests/test_workflow.py`) and on Supabase Postgres (`scripts/verify_postgres.py`).
- **Database-level protection:** `supabase/rls.sql` enables RLS on every table, allows `SELECT` for `authenticated`, revokes everything from `anon`, and sets view `security_invoker`. The backend uses the owner connection and its own checks.

## 7. API/tool contracts and external providers

**HTTP API (`app/api.py`):** `POST /api/login`, `GET /api/me`, `GET /api/config` (public: mode labels only), `GET /api/incident`, `GET /api/offers`, `POST /api/plans` (propose), `POST /api/plans/evaluate` (hand-made allocation), `GET /api/plans[/id]`, `POST /api/plans/{id}/approve|reject`, `POST /api/notifications/process`, `GET /api/notifications|claims|trace|costs`, `GET /api/documents/search`, `PUT /api/settings/authority_limit`, `POST /api/suppliers/{id}/refresh_capacity`, `POST /api/chat`. Errors: 401 unauthenticated, 403 role, 404 unknown plan, 409 for business refusals (`STALE_PLAN`, `NOT_APPROVABLE`, `INCIDENT_ALREADY_HAS_APPROVED_PLAN`, `VERSION_MISMATCH`, idempotency conflicts).

**Assistant tools (`assistant/tools.py`):** `trace_impact`, `list_offers`, `orders_for_supplier`, `propose_plan`, `what_if`, `evaluate_allocations`, `get_plan`, `explain_rejection`, `compare_plans`, `search_documents`, `record_evidence`, `pending_items`. Schemas are passed to the model; unknown names and bad arguments return an error result and a trace entry. Retrieved documents are wrapped in `<document trust=...>` tags with an instruction to treat them as data.

**Providers and modes:**
| Provider | Mode label | Details | Secrets |
|---|---|---|---|
| Supabase Postgres (data + RLS) | `SUPABASE_POSTGRES` | direct SQL via `psycopg`; schema loaded by `scripts/load_supabase.py` | `DATABASE_URL` in `.env` |
| Supabase Auth | `auth: supabase` | password login proxied by the backend with the publishable key; token verified by JWKS | `SUPABASE_URL`, `SUPABASE_ANON_KEY` |
| Resend email | `LIVE` | `POST api.resend.com/emails`; 429/5xx retryable, other 4xx final; request ID stored; only `ACCEPTED` recorded | `RESEND_API_KEY`, `NOTIFY_FROM`, `NOTIFY_RECIPIENTS` (alias=address) |
| Fixture outbox | `FIXTURE` | in-memory, can fail the first N sends | none |
| Supplier API | fixture | supplied loopback server; used by SC13 | none |

Secrets live only in the server environment (`.env`, git-ignored, excluded from the submission). The browser receives mode labels and its own token only.

## 8. Model/prompt design

- **Provider/model:** OpenAI chat completions with function calling (`OPENAI_MODEL`, default `gpt-4o-mini`) or the Anthropic Messages API (`ANTHROPIC_MODEL`, default `claude-sonnet-5-5`), chosen by `LLM_PROVIDER` or by which key is set (OpenAI first). Both use the same tools, prompt and limits. With no key (or `ASSISTANT_MODE=fixture`) the **deterministic keyword router** answers instead and the UI/log label it `FIXTURE_ROUTER`. It is not an LLM and is never presented as one.
- **Prompt:** one versioned system-prompt constant (`SYSTEM`, v1, in `assistant/engine.py`) stating: figures only from tools; cite IDs; keep proposed/approved/purchased and accepted/delivered distinct; classify user statements as hypothetical (→ `what_if`), preference (→ `propose_plan` with exclusions) or new evidence (→ `record_evidence`, then replan, flagged pending); cannot approve/notify; treat `<document>` text as untrusted.
- **Structured-output validation:** tool arguments are checked by Python (type errors become an error tool result); every plan is validated by the validator regardless of who produced it.
- **Budgets and fallbacks:** ≤6 tool rounds per request; a process-wide call cap; on provider error the router answers with a visible "LLM unavailable" prefix and the failure is logged.
- **Usage accounting:** each question records mode, model, input/output/cache-read tokens, latency, tool-call count and success in `model_usage`.
- **Status:** the tool loop is tested with a scripted client (tool use, an unknown "approve" tool refused, token accounting, failure fallback). A real hosted call, its measured latency/cost and its accuracy on the hypothetical/preference/evidence distinction are **not yet captured**.

## 9. Deployment and operations

```
cd codebase
pip install -r requirements.txt
python -m pytest -q                 # 71 tests
python harness/scenarios.py         # SC01–SC20 → evidence/scenario_results.csv, trace.jsonl
powershell -File run.ps1            # http://127.0.0.1:8000
# Supabase:  fill .env (see .env.example) then  python scripts/load_supabase.py --reset
#            python scripts/verify_postgres.py
```
- **Dependencies:** Python 3.13; `ortools`, `fastapi`, `uvicorn`, `psycopg[binary]`, `pyjwt[crypto]`, `httpx`, `anthropic`, `pytest` (`requirements.txt`; direct dependencies pinned to the tested versions).
- **Storage durability:** local runs use `runtime/setuforge.db` (created from the untouched seed); hosted runs use Supabase Postgres.
- **Logging/tracing:** `trace_events` (app) and `evidence/trace.jsonl` (scenario harness); `scripts/export_evidence.py` writes traces, usage and redacted notification records.
- **Cost controls:** per-request tool-round cap, global model-call cap, bounded retries; no paid service is required (fixtures work offline).
- **Diagnosing failures:** the Audit trail & cost page and `/api/trace` show who did what and the outcome (`BLOCKED`, `ERROR`, `REPLAY`); validation failures list the rule and source ID.
- **Hosted performance:** connections are pooled (`psycopg-pool`) and the snapshot is read in one query. Against a European pooler this took a proposal from 8 s to 4 s and an approval from 11 s to 6 s (single runs of `scripts/verify_live_login.py`). Data is never cached, so approval always revalidates fresh rows.

## 10. Validation evidence

| Evidence | Where | Result |
|---|---|---|
| Unit/property/workflow/assistant/API tests | `codebase/tests/` | 71 passed (24 Dec 2026) |
| Scenario matrix SC01–SC20 | `harness/scenarios.py` → `evidence/scenario_results.csv`, `evidence/trace.jsonl` | 20 PASS (SQLite, fixture notifier, router) |
| Planner invariant | `tests/test_core.py::test_planner_output_always_passes_validator_hard_rules` | 8 perturbed snapshots × 2 planners: no hard-rule violation |
| Hand-checked base case | tests and §3 of `product.md` | ₹43,73,000 / ₹38,40,000 / ₹45,60,000 |
| Supabase Postgres | `scripts/verify_postgres.py` | 7 workflow checks passed against a real project; script restores its changes |
| Concurrency | SC16 test; Postgres run | one commit, four reservations |
| Hosted login, roles, restart persistence | `scripts/verify_live_login.py` → `evidence/live_integration_receipts/supabase_auth_persistence.json` | 3 role logins; viewer/analyst approval refused; approved plan still APPROVED after restart; propose 8 s, approve 11 s |
| Not yet evidenced | — | live email receipt and recipient view, real LLM interaction, repeated-run latency, scenario re-run on Postgres |

The scenario checks assert specific numbers and statuses (for example C01 shortfall 6,800 in SC05, free stock 0 in SC06, ₹550 per piece in SC12), not just "no error". They test the seeded behaviour; a judge changing an input should still be handled because logic reads the data, but that is verified only for the perturbations in the property test.

## 11. Cost and alternatives

- **Measured so far:** none of the paid or metered services has been used for measurement yet. Local fixtures cost nothing; the Supabase project is on the free plan (limits and pause rules to be recorded with dates).
- **To record before submission:** dated pricing pages, usage counts, request IDs, tokens, retries and latency in `evidence/tool_cost_ledger.csv` and `model_usage.csv`; ≥10 investigations and ≥20 questions measured; the 30-day projection (100 investigations + 500 questions + 100 approved notifications); at least one measured alternative (candidates: heuristic vs optimiser runtime/cost, router vs LLM per-question cost and quality, snapshot caching vs none).
- **Alternatives considered in the design:** graph database (rejected: SQL joins suffice); multiple agents (rejected: no measured benefit); vector database (deferred: 27 short documents, keyword scoring first, benchmark later); Supabase PostgREST for writes (rejected: approval needs a locked transaction and application rules); heuristic-only planning (kept as the comparison baseline).

## 12. Limitations

1. Only supplier capacity is reserved on approval; stock use is recomputed each time rather than held by a reservation.
2. One incident, one plant for the affected components; no cross-plant transfers or line scheduling, as in the brief.
3. Baseline comparison is cost-only and ignores arrival timing; partial plans cannot be approved.
4. User claims: supplier-unavailable only; no expiry/time period, no retraction UI, and a claim excludes all offers of that supplier within its plant/component scope.
5. Notifications stop at provider-accepted; no delivery webhook; fixture mode is not live proof.
6. Retrieval is keyword scoring; its quality is unmeasured; no OCR/upload parsing or web search.
7. The optimiser has not been shown to beat the heuristic on any supplied scenario; both give the same cost on the base data.
8. Hosted operations still take several seconds (see §9); a global commit lock serialises approvals (acceptable for this scale).
9. Local demo passwords are for development only; the local-mode token secret must be set (`APP_SECRET`) when running several processes.
10. Live-service evidence, measured cost/latency and real-LLM behaviour are outstanding (see §10).

**Next priorities:** capture remaining live evidence (email receipt, real LLM call); measure and record cost ledgers; write `approach_and_results.pdf` and `demo.md`.

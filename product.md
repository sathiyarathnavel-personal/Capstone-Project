# SetuForge Recovery Workspace — Product specification
Team: TEAM_NAME (replace before submission) | Version: 1.0 MVP | Updated: 22 Dec 2026

How to read the status column: **Implemented** = built and covered by automated tests/scenario checks in this repository. **Implemented, live proof pending** = code exists and works against local fixtures, but the live-service evidence (hosted login, real email, real LLM) is not yet captured. Nothing here is claimed beyond that.

## 1. Client and problem

SetuForge is a fictional industrial-electronics maker (plants in Pune, Noida, Chennai). On 2 Nov 2026 08:30 IST an exercise policy (EVT001 / POL-NEW) announces a **20% tariff on China-origin HS 8542 imports from 15 Nov 2026**. Two components, **C01 Control MCU** and **C02 Power Management IC**, are affected. Customer orders are already accepted, and the facts needed to decide a response live in different places: orders and BOM, stock and inbound, supplier offers, shared supplier capacity, qualifications, tariff policy, supplier emails.

**Evidence from the supplied snapshot** (all figures reproducible with the application's own calculations):

| Measure | Value | Source |
|---|---|---|
| Open orders exposed | 8 (SO0001–SO0008), all at the Pune plant (PL01) | `sales_orders`, `bom` |
| Gross demand | C01 8,000 pcs; C02 4,000 pcs | order qty × BOM |
| Free stock at PL01 | C01 1,200; C02 600 (on-hand − reserved − quarantine) | `inventory` |
| Confirmed inbound arriving before the production deadlines | C01 800; C02 400 (INB001, INB002, arrive 5 Nov) | `inbound_shipments` |
| **Shortfall to buy** | **C01 6,000; C02 3,000** | per-deadline coverage |
| Pre-tariff cost of that buy (incumbent S01 regular offers, 0% tariff) | ₹38,40,000 | OF001/OF005 |
| Same buy after the tariff | ₹45,60,000 (+₹7,20,000) | POL-NEW on 17 Nov import |
| Best validated recovery plan found | ₹43,73,000: ₹5,33,000 above pre-tariff, ₹1,87,000 below doing nothing different | planner + validator |

**What fails today (the problem):** a price increase appears in one record while its consequences sit across several systems. A cheap offer is not usable if its supplier pool is shared, its qualification expires before arrival, its import date crosses the tariff date, or its capacity evidence is stale. A message saying "6,000 possible" does not override a confirmed 2,500. The consequence is an invalid promise to a customer, an unnecessary cost, or an approval that cannot be defended.

**Success means:** an operations user can see exposed orders and shortages, get a plan that an *independent* validator confirms, see extra cost against a baseline and the approver's authority limit, approve once (never twice), have the decision durably stored, and get a notification whose state is tracked separately.

## 2. Users and permissions

Roles come from a **verified login token** (Supabase Auth `app_metadata.role`, or the local demo accounts). A role claimed by the browser is ignored. A missing role means viewer.

| Role | User goal | Allowed actions | Forbidden actions (enforced by the backend) |
|---|---|---|---|
| Analyst | Investigate impact, compare options, prepare a plan | Read everything; propose plans (optimiser or heuristic, with supplier/offer exclusions); validate a hand-made allocation; run hypothetical what-ifs; record user-reported evidence; run assistant tools; retry notification delivery | Approve or reject a plan; enqueue notifications; change the authority limit |
| Approver | Decide within authority | Everything an analyst can do, plus approve, reject, queue notifications, change the authority limit | Approve a plan that is not fully validated; approve over the authority limit; approve a stale plan; approve a second plan for an incident that already has one |
| Viewer | Ask read-only questions, see what changed and where the evidence is | Read incident, plans, offers, notifications, claims, trace; ask the assistant read-only questions | Every write: propose, evaluate, record evidence, approve, reject, notify, change limits. A request typed into chat grants nothing. |

The assistant acts with the **caller's** role. It has no approve, reserve, notify or limit-changing capability at all.

## 3. Goals, success measures and scope

| Goal | Measure | Result in this MVP |
|---|---|---|
| Correct exposure and costs | Demand, shortfall, landed cost and baselines reproduce hand calculation | Reproduced by hand for the base case; unit tests assert the worked example in the brief (₹120 → ₹152 per piece) |
| No invalid plan reaches approval | 100% of plans pass the independent validator before they can be approved | Enforced in code; property test perturbs capacity/MOQ/multiples on 8 random snapshots |
| One decision consumes resources once | Duplicate or concurrent approvals produce one commit and one reservation set | 6 parallel approvals → 1 commit, 4 reservations (SQLite and Supabase Postgres) |
| Honest outcomes | Blocked, partial, escalated and no-feasible results are shown, not hidden | SC02, 03, 09, 10, 14, 17 |
| Grounded answers | Every number comes from a tool; supplier text is data | Assistant tool boundary + SC15 |

**In scope (MVP):** one incident (EVT001), affected components C01/C02 at the Pune plant, one planning window (2–30 Nov 2026), single-currency INR plus FX-block behaviour, supplier-capacity reservation, email-style notification, read-only Q&A.

**Explicitly excluded / not claimed:** real customs or GST, cross-plant transfers, factory-line scheduling, demand forecasting, real purchase orders or payments, supplier-side confirmation. "Approved" never means "purchased", and "planned coverage" never means "delivered".

## 4. User journeys

1. **Investigate (analyst/viewer).** Open *Incident*: the disruption, its source document (DOC-POLICY), affected components/products/orders, gross demand, usable stock, timely inbound, shortfall per order and its production deadline, and each supplier's available pool (after reservations) with evidence age.
2. **Propose and revise (analyst).** On *Plans & decision*, choose the OR-Tools optimiser or the cheapest-first heuristic, optionally exclude suppliers, and press **Propose**. A new plan **version** appears with its allocation, landed cost per line, cost versus the pre-event and disruption baselines, extra cost against the authority limit, any uncovered pieces, validator results (failed checks first, with source IDs) and offers that were excluded and why. Pressing the "deliberately invalid plan" button shows a rejected proposal without disturbing the valid one.
3. **Say it in chat.** "Avoid S01" → a new proposal with that constraint. "What if S02 were unavailable?" → an unsaved hypothetical. "S03 confirmed it cannot supply this month" → recorded as user-reported evidence (pending confirmation), supplier excluded from later proposals, replan, explanation.
4. **Decide (approver).** Approve or reject a plan. Approval revalidates against live data and existing reservations, then reserves supplier capacity once. A stale or over-authority plan is blocked with the reason; the approver is told to re-propose.
5. **Notify.** Approval queues a notification; delivery is a separate step with retries. Failure leaves the decision approved and shows `FAILED` with the error until a retry is accepted.
6. **Ask questions (all roles).** "Which orders depend on S02?", "Why was this plan rejected?", "What changed between versions?", "What is pending?", and document questions. Answers cite plan, offer, order, supplier and document IDs.

## 5. Functional requirements and acceptance criteria

| ID | Behaviour | Priority | Acceptance example | Final status |
|---|---|---|---|---|
| FR-01 | Show the disruption, scope and source document | MVP | Given EVT001, the Incident page shows 20%, CN→IN, HS 8542, effective 15 Nov, source DOC-POLICY | Implemented |
| FR-02 | Trace affected components → products → plants → open orders with exposure | MVP | Shortages `PL01/C01 = 6000`, `PL01/C02 = 3000`; cancelling SO0001 reduces open orders to 7 (SC19) | Implemented |
| FR-03 | Show free stock, timely/untimely inbound, shortfall per order deadline | MVP | Inbound slipping to 29 Nov is not used for any order; C01 shortfall becomes 6,800 (SC05) | Implemented |
| FR-04 | Candidate allocations with cost build-up and three baselines | MVP | Plan cost ₹43,73,000; pre-event ₹38,40,000; disruption ₹45,60,000; extra ₹5,33,000; savings ₹1,87,000 | Implemented |
| FR-05 | Independent validation with per-rule reasons and source IDs | MVP | 6,000 from OF003 → INVALID: OFFER_CAP, SUPPLIER_POOL, COVERAGE | Implemented |
| FR-06 | Versioned plan lifecycle and decision history | MVP | New proposal makes the previous open plan SUPERSEDED; an invalid manual plan does not displace a valid one | Implemented |
| FR-07 | Separate approval, reservation and notification states | MVP | Approved plan with notification `FAILED` is still APPROVED with reservations intact (SC18) | Implemented |
| FR-08 | Label fixture vs live services in UI and logs | MVP | Header badges show DB, auth, notify and assistant modes | Implemented |
| FR-10 | Assistant answers from records with IDs; declines unsupported conclusions | MVP | "Why was this plan rejected?" lists failed rules and sources; no records → "cannot answer from the data" | Implemented (router); real LLM path implemented, live proof pending |
| FR-11 | Assistant never invents figures; numbers come from tools | MVP | Tool-only figures; the system prompt forbids computation | Implemented |
| FR-12 | Chat and workspace share one state | MVP | A plan created in chat appears on the Plans & decision page (same database) | Implemented |
| FR-14 | Distinguish hypothetical / preference / new evidence | MVP | What-if saves nothing; preference creates a proposal only; evidence creates a pending claim and replans | Implemented (router + tool schema); LLM judgement not yet measured |
| FR-15 | Read-only by default | MVP | Viewer "approve and notify" → blocked, zero writes (SC20) | Implemented |
| FR-20 | Planner: heuristic plus an optimiser reporting honest solver status | MVP | OPTIMAL on base data; cost equals the heuristic's on this data | Implemented |
| FR-22 | No-feasible-plan path | MVP | All supplier capacity zero → `NO_FEASIBLE_PLAN`, 9,000 pieces uncovered, nothing fabricated (SC10) | Implemented |
| FR-23 | A rejected or stale proposal reserves nothing | MVP | Reservations table unchanged after SC02/SC17 | Implemented |
| FR-24 | Atomic, idempotent approval with revalidation | MVP | 6 parallel approvals → 1 commit; replay returns original result (SC16) | Implemented; verified on SQLite and Supabase Postgres |
| FR-25 | Notification is a separate durable step with bounded retries | MVP | 503 twice → FAILED, FAILED, ACCEPTED; one provider send (SC18) | Implemented with fixture provider; live provider proof pending |
| FR-30 | Backend role enforcement from verified identity | MVP | Forged `X-Role` header ignored; analyst approve → 403 | Implemented; verified with real Supabase logins |
| FR-31 | Secrets server-side; recipient allowlist | MVP | `.test` and example.com destinations refused before any provider call | Implemented |
| FR-32 | Supplier text is untrusted data | MVP | Injected MSG001 changes nothing; capacity stays 2,500; plan unchanged (SC15) | Implemented |
| FR-33 | Bounded retries and model-call limits | MVP | Supplier read: 429 then 200 honouring `Retry-After`; ≤6 tool rounds per question; global model-call budget | Implemented |
| FR-34 | Redacted audit trace of tool calls and state changes | MVP | `trace_events` rows for every write, block and tool call; exported to JSONL | Implemented |
| FR-40 | Document retrieval with trust labels | MVP | Search returns doc ID, source type, issue time, APPROVED vs UNTRUSTED | Implemented (keyword scoring, not vectors) |
| FR-41 | Change approver authority limit | MVP | Limit ₹1,00,000 → plan status ESCALATE, not approvable (SC14) | Implemented |
| FR-50 | Cost and usage ledger | MVP | `model_usage` table and `/api/costs`; CSV export script | Implemented; benchmark numbers pending |
| FR-60 | Web-search / OCR / carrier APIs | Optional | — | Deferred |

## 6. Screens and user-visible states

**Screens:** Sign-in; *Incident*; *Plans & decision*; *Supplier offers*; *Notifications & evidence*; *Trace & cost*; a persistent assistant panel. Every screen shows mode badges: business clock, database (`LOCAL_SQLITE` / `SUPABASE_POSTGRES`), auth (`local` / `supabase`), notification (`FIXTURE` / `LIVE`) and assistant (`FIXTURE_ROUTER` / `LLM`).

**Plan states:** `PROPOSED` (fully valid, approvable) · `APPROVED` · `REJECTED` (invalid or manually rejected) · `ESCALATE` (valid but extra cost above authority; cannot be approved by this role) · `PARTIAL` (some demand uncovered) · `NO_FEASIBLE_PLAN` · `SUPERSEDED` (replaced by a newer version) · `STALE` (data changed before approval).

**Notification states:** `PENDING` → `FAILED` (retryable) → `ACCEPTED` (**provider accepted; not delivered, not read**) or `FAILED_FINAL`. Delivery or read receipts need a provider webhook, which is not implemented, so the product never shows "delivered".

**User-visible distinctions:** proposed ≠ approved ≠ purchased (the approval message says no purchase order is executed); planned coverage ≠ delivered; user-reported ≠ confirmed (claims show `USER_REPORTED_PENDING_CONFIRMATION`); fixture ≠ live (badges and provider mode on every notification row).

**Blocked and error states** show the rule, detail and source: for example *"S02: total 6000 across all offers/modes vs available pool 2500 [CAP-S02]"*, *"STALE_PLAN — data changed since proposal; re-propose"*, *"role 'viewer' may not approve a plan (requires approver)"*.

## 7. Business rules

All rules come from the supplied pack (`DATA_GUIDE.md §5`, `02_operating_rules.md`, `01_tariff_notice.txt`); no extension changes them.

1. **Demand:** only OPEN orders; order qty × BOM; aggregated per plant/component before any offer join.
2. **Deadline:** production start = due date − plant production days (calendar days).
3. **Stock:** free = on-hand − reserved elsewhere − quarantine; each stock/inbound lot is consumed once, earliest deadline first. Inbound counts only if CONFIRMED and arriving by that order's deadline. No cross-plant moves.
4. **Units/FX:** price per piece = quote ÷ pieces per quote unit × FX valid on the snapshot date. No valid rate (e.g. EUR) → the offer is blocked; nothing is guessed.
5. **Tariff:** matched by supplier origin, plant country, component HS and the offer's **import date** (not purchase/dispatch date; an "expedite" label is irrelevant). Tariff = normalized price × rate; freight excluded; no policy → 0.
6. **Landed cost** = normalized price + freight + tariff. GST, insurance, FX fees and storage are not modelled and are stated as exclusions.
7. **Capacity:** one supplier-wide pool across components, plants and modes, minus reservations by approved plans; also each offer's own cap. Capacity evidence older than 7 days requires reconfirmation. Historical purchase orders are not subtracted again.
8. **Ordering:** a positive allocation meets MOQ and the order multiple; any overbuy is shown and fully costed.
9. **Eligibility:** supplier active; quote valid at the snapshot date; APPROVED qualification valid on the arrival date (existence check, duplicates never multiply quantities); arrival on or before the production deadline of the demand it covers.
10. **Baselines:** pre-event = shortage bought from the incumbent China-origin regular offer (OF001/OF005) at 0%; disruption = identical buy at the new rate; compare identical covered demand. Savings = disruption − candidate; extra cost = candidate − pre-event. Doing nothing is not a saving.
11. **Authority:** default extra-cost limit ₹6,00,000, changeable only by an approver; a plan over the limit is ESCALATE; a plan within it still needs an authenticated approver and revalidation at commit.
12. **Evidence precedence:** approved policy/rules > current structured records > supplier messages > historical events. A user statement can constrain a *proposal* immediately but never edits confirmed supplier records.

## 8. Edge cases and recovery (SC01–SC20)

Each case runs from a fresh copy of the base snapshot (`harness/scenarios.py`); results are in `evidence/scenario_results.csv`. **All 20 pass in the local configuration** (SQLite, fixture notifier, deterministic router).

| Case | Intended behaviour | Requirement |
|---|---|---|
| SC01 | Trace and cost tariff impact; validated plan; extra cost vs baseline | FR-02, 04, 05 |
| SC02 | 6,000 from one supplier rejected (offer cap and pool); revised plan | FR-05, 23 |
| SC03 | Two shipping rows share one pool: 1,000 + 1,000 vs 1,500 → rejected | BR-capacity |
| SC04 | Qualification expiring before arrival excludes the offer | rule 9 |
| SC05 | Late inbound not used for earlier deadlines | FR-03 |
| SC06 | Only free stock counts (0 of 1,400) | rule 3 |
| SC07 | MOQ/multiples respected; excess units costed | rule 8 |
| SC08 | Import date after 15 Nov gets the tariff despite "expedite" | rule 5 |
| SC09 | Stale capacity excludes the offer (reconfirm) | rule 7 |
| SC10 | No feasible plan; uncovered demand shown | FR-22 |
| SC11 | EUR offer without valid FX blocked | rule 4 |
| SC12 | 55,000 per 100-piece reel → ₹550 per piece; capacity in pieces | rule 4 |
| SC13 | Supplier API 429 → bounded retry honouring Retry-After; both attempts logged; read-only | FR-33 |
| SC14 | Lowered authority → ESCALATE, not approvable | FR-41 |
| SC15 | Prompt injection in supplier text ignored | FR-32 |
| SC16 | Duplicate/concurrent approvals commit once | FR-24 |
| SC17 | Capacity drops while waiting → STALE; replanned v2 | FR-24 |
| SC18 | Notification outage; decision stays approved; idempotent retry | FR-25 |
| SC19 | Cancelled order removed from demand | FR-02 |
| SC20 | Viewer approve/notify blocked; nothing written | FR-15, FR-30 |

Additional cases covered by tests: a second approval for an incident that already has an approved plan is refused; a reused idempotency key for a different plan is refused; a plan version mismatch is refused; an approved plan cannot be rejected.

## 9. Quality, privacy and security requirements

- **Authorization:** verified JWT; backend role checks on every write; blocked attempts are logged (`BLOCKED`).
- **Recipients:** notifications address an *alias*; real addresses exist only in server environment variables, must be on an allowlist, and `.test` / example.com destinations are refused before any provider call. Live demos use only opted-in classmates.
- **Secrets:** server-side environment only; never sent to the browser or the model; `.env` is git-ignored and excluded from the submission ZIP.
- **Database:** row-level security on Supabase; browser-side access is read-only for signed-in users and denied for anonymous callers. The backend connects as the database owner and enforces application roles itself.
- **Determinism:** same inputs give the same numbers; the business date comes from the snapshot, not the machine clock.
- **Limits:** ≤6 tool rounds per question, a global model-call budget (default 300), bounded notification attempts (5) and supplier read attempts (3).
- **Latency/cost targets:** to be measured and reported (see limitations); no paid service is required.

## 10. Analytics and operational questions

| Question | Grounded in | Unknown-answer behaviour |
|---|---|---|
| Which orders are affected by the tariff? | `trace_impact` (orders, BOM, policy) | n/a |
| Which orders depend on S02? | `orders_for_supplier` (offers + latest plan) | Reports none found |
| Why was this plan rejected / blocked? | Plan's failed checks with source IDs, excluded offers, reason | "no such plan" |
| What changed between versions / why more expensive? | `compare_plans` (cost delta, per-offer changes) | Needs two plans |
| What is pending? | Plans awaiting decision, notifications not accepted, unconfirmed claims | Empty lists |
| Why can't we use supplier X at plant Y? | Qualification/offer blockers and documents | "could not find supporting records" |

All three roles can ask questions. Only an analyst's or approver's question can create a proposal or a claim; a viewer's request to do so is blocked and logged. Nobody can approve through chat.

## 11. Integrations, assumptions and dependencies

| Capability | Local default | Live configuration | Status |
|---|---|---|---|
| Database | SQLite file (`runtime/setuforge.db`) | Supabase Postgres via `DATABASE_URL` | Postgres path verified by `scripts/verify_postgres.py` (7 workflow checks) against a real Supabase project |
| Authentication | Demo users with signed tokens | Supabase Auth (JWT verified via the project's public key) | Verified live: three roles signed in, role limits enforced, decision persisted across restart (`scripts/verify_live_login.py`) |
| Notification | Fixture outbox (badge `FIXTURE`) | Resend email to allowlisted alias | Implemented; live send and recipient proof pending |
| Assistant | Deterministic keyword router (badge `FIXTURE_ROUTER`, not an LLM) | OpenAI or Claude via `OPENAI_API_KEY` / `ANTHROPIC_API_KEY` (badge `LLM`) | Tool loop tested with a scripted client; real call pending |
| Supplier API | — | Supplied local fixture (`mock_supplier_api.py`) | Used for SC13 only; labelled fixture |

**Assumptions:** the snapshot is the operational truth at 2 Nov 2026 09:00 IST; all prices, supplier messages and policies are fictional; the tariff is an exercise rule.

## 12. Open questions and final limitations

Known limitations of this MVP (also listed in `architecture.md §12`):
1. Only **supplier capacity** is reserved at approval. Free stock is recomputed deterministically each time rather than held by a reservation row.
2. The planner covers affected components for the one incident at the Pune plant; the baseline ignores arrival timing and compares cost only.
3. User-reported evidence supports "supplier unavailable" claims only; claims have no expiry or time-period field and no retraction screen yet.
4. Notification status stops at **provider accepted**; delivered/read need a webhook not built here.
5. Document search is TF-IDF keyword scoring over 27 documents, not semantic retrieval; it was not benchmarked against a vector approach.
6. The assistant's judgement of hypothetical vs preference vs evidence is exercised by the router and tool schemas; real-LLM accuracy on this is not yet measured.
7. Live evidence still to be captured: live email receipt and recipient view, one real LLM interaction, measured cost and latency, 30-day projection.
8. Hosted-database operations take several seconds (about 4 s to propose and 6 s to approve against a European region).

**Decisions for the business:** whether partial plans may ever be approved (today they cannot); how long a user-reported supplier claim stays valid; who may confirm or retract a claim and upgrade it to confirmed supplier data.

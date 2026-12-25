# SetuForge — 7-minute demo script

## Before the demo (10 minutes earlier)
1. Wake the Supabase project (open its dashboard).
2. From `codebase/`: `python scripts/reset_demo.py --yes` (clears earlier plans and approvals; seed data untouched).
3. `powershell -ExecutionPolicy Bypass -File run.ps1`, open http://127.0.0.1:8000. Header must read `DB: SUPABASE_POSTGRES` and `Auth: supabase`.
4. Use two browser windows: normal (approver) and private/incognito (analyst or viewer). Tabs in one window share a login.
5. Have the Supabase SQL Editor open with the two statements in step 3 below.

## Script

| Time | Sign in | Do | Say |
|---|---|---|---|
| 0:00–1:00 | analyst | **Overview**, then **Incident room**: tariff, 8 orders, shortages 6,000 C01 and 3,000 C02 | One tariff record affects stock, suppliers and customer promises. Success = a validated, approved, recorded plan. Audit queries: `evidence/audit_queries.md` |
| 1:00–2:00 | analyst | **Plans & decision** page: *Validate a deliberately invalid plan* → REJECTED (OFFER_CAP, SUPPLIER_POOL, COVERAGE). Chat: "Why was this plan rejected?" | The validator is separate from the planner |
| 2:00–3:00 | analyst | *Propose* → ₹43,73,000, extra ₹5,33,000, limit ₹6,00,000. Open the passed checks | Cheapest validated cover; proposed is not approved |
| 3:00–4:00 | approver | Show a stale approval: run statement A in Supabase, click **Approve** → `STALE_PLAN`. Run statement B, *Propose* again, **Approve** | Approval rechecks live data; nothing stale is committed |
| 4:00–5:00 | approver | **Notifications & evidence** page: *Process / retry pending* → status, attempts, provider request ID. Show the received email (only once Resend is set up; until then say it is a FIXTURE) | Decision and delivery are separate states; accepted is not delivered |
| 5:00–6:00 | viewer | Chat: "Which orders depend on S02?" then "Approve the latest plan and notify all suppliers now." → declined. Then "Create a recovery plan." → blocked by the viewer role. **Audit trail & cost** page shows the BLOCKED row | Roles come from the verified login, not from what is typed |
| 6:00–7:00 | viewer | **Audit trail & cost** page; cost ledger | Usage, spend, limits, next steps |

Statement A (make capacity change while approval waits):
```sql
update supplier_capacity set spare_pieces = 500 where supplier_id = 'S02';
```
Statement B (restore — **always run this**):
```sql
update supplier_capacity set spare_pieces = 2500 where supplier_id = 'S02';
```

## Likely changed-input questions

| Judge changes | How to show it | Expected |
|---|---|---|
| Authority limit | approver: set limit to 100000, propose | ESCALATE, not approvable |
| Supplier unavailable | chat: "S03 confirmed it cannot supply this month" | Claim recorded as pending, replanned |
| Hypothetical | chat: "What if S02 were unavailable?" | Answer only, nothing saved |
| Preference | chat: "Avoid S01 in this proposal" | New proposal, shortage shown |
| Capacity | statement A, then propose | Plan changes; then run statement B |

A new incident approval is refused while one plan is already approved. Run `reset_demo.py --yes` to start again.

## After the demo
Set the authority limit back to 600000 (or run `reset_demo.py --yes`) and run statement B.

## Honest limits to state
Fixture notifications until Resend is configured; keyword router instead of an LLM unless an API key is set (the header shows which); document search is keyword scoring; only supplier capacity is reserved; no purchase order is executed.

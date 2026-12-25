# SetuForge operating rules v1.0

All companies, contacts, prices, policies and events in this pack are fictional.
The snapshot is 2026-11-02 09:00 Asia/Kolkata. Evaluate against this clock.
The single planning window is 2026-11-02 through 2026-11-30 inclusive.

## Demand and stock
Only OPEN sales orders create demand. Each order has one line in v1.
Demand = order quantity * BOM pieces per product, grouped by plant/component.
Available stock = on_hand - reserved_elsewhere - quarantine. Reservations are
for commitments outside the supplied OPEN orders; do not subtract them twice.
Inbound counts only when CONFIRMED and arriving by that order's production
start deadline. Pending/cancelled inbound is excluded. Consume any usable stock
or inbound once across orders. No cross-plant transfers are provided in the MVP.
Production start deadline = due_date minus plant.production_days calendar days.
All dates are calendar days; no holidays, work shifts or factory-line contention.

## Procurement
Currency must have a valid FX rate for the snapshot date. Missing rates require
clarification; never assume EUR=INR. Normalize quote units to pieces before cost.
For a positive allocation, MOQ and order multiples apply independently per offer.
Order no more than offer_cap_pieces. Aggregate ALL allocations for a supplier
across components, plants and modes against supplier_capacity.spare_pieces.
Capacity is interchangeable component pieces for this simplified window. It
already excludes existing external commitments. Do not subtract history again.
Only active suppliers with APPROVED, current component/plant qualifications
can supply. Qualification must cover planned arrival date. Quotes must be valid
at snapshot date; capacity evidence older than 7 days requires reconfirmation.
The offer's import_date and expected_arrival_date are fixed confirmed windows
for this exercise, not live lead-time predictions. An order must be placed by
valid_until to retain that window; arrival must meet production deadlines.

## Costs and decisions
Landed INR/piece = normalized INR price + freight INR/piece + applicable tariff.
Tariff = normalized INR price * applicable rate. No GST, insurance, FX fees,
storage cost or customs valuation adjustments are modeled. Show exclusions.
Compare affected-component procurement only, covering identical demand. The
pre-disruption baseline uses OF001/OF005 REGULAR prices and zero tariff.
The disruption baseline uses those same offers at the new applicable tariff.
Savings = disruption baseline - candidate cost. Extra cost = candidate cost
- pre-disruption baseline. Do not label scenario savings as booked profit.
Default extra-cost authority limit is INR 600000. A feasible plan over the limit
needs escalation; it cannot be approved under this role. Stock and purchases
remain proposed until authorized. Feasibility does not prove global optimality.

## Authority and evidence
Analysts investigate/propose; operations approvers approve within authority;
viewers ask read-only questions. A role string submitted by the browser is not
authentication. Approved plans are versioned; revalidate live capacity and stock
before the atomic commit. Repeated approval cannot create duplicate reservations.
Record proposal, validation, rejection, revision, approval and notification states.
Use human approval before any notification that communicates a commitment.
Only allowlisted, opted-in classmates may receive live demo messages. .test
addresses in data are placeholders and must never be used as real recipients.
No actual payment, customs filing or supplier purchase order execution is required.

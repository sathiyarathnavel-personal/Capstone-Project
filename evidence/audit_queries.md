# Data audit queries

Source: `seed/setuforge_operations.db` (snapshot 2 Nov 2026 09:00 IST, read-only). Regenerate with `python scripts/audit_queries.py`.

## AQ1. Which open orders are exposed to the tariff, and by how much?

```sql
SELECT o.order_id, o.customer_id, o.due_date, date(o.due_date, '-'||p.production_days||' days') AS production_deadline,
       b.component_id, l.quantity*b.pieces_per_product AS pieces
FROM sales_orders o JOIN sales_order_lines l USING(order_id) JOIN plants p USING(plant_id)
JOIN bom b USING(product_id) JOIN components c USING(component_id)
WHERE o.status='OPEN' AND c.hs_code='8542'
ORDER BY b.component_id, production_deadline, o.order_id
```

| order_id | customer_id | due_date | production_deadline | component_id | pieces |
|---|---|---|---|---|---|
| SO0004 | CU005 | 2026-11-24 | 2026-11-21 | C01 | 500 |
| SO0008 | CU009 | 2026-11-24 | 2026-11-21 | C01 | 1500 |
| SO0001 | CU002 | 2026-11-25 | 2026-11-22 | C01 | 500 |
| SO0005 | CU006 | 2026-11-25 | 2026-11-22 | C01 | 1500 |
| SO0002 | CU003 | 2026-11-26 | 2026-11-23 | C01 | 500 |
| SO0006 | CU007 | 2026-11-26 | 2026-11-23 | C01 | 1500 |
| SO0003 | CU004 | 2026-11-27 | 2026-11-24 | C01 | 500 |
| SO0007 | CU008 | 2026-11-27 | 2026-11-24 | C01 | 1500 |
| SO0004 | CU005 | 2026-11-24 | 2026-11-21 | C02 | 500 |
| SO0008 | CU009 | 2026-11-24 | 2026-11-21 | C02 | 500 |
| SO0001 | CU002 | 2026-11-25 | 2026-11-22 | C02 | 500 |
| SO0005 | CU006 | 2026-11-25 | 2026-11-22 | C02 | 500 |
| SO0002 | CU003 | 2026-11-26 | 2026-11-23 | C02 | 500 |
| SO0006 | CU007 | 2026-11-26 | 2026-11-23 | C02 | 500 |
| SO0003 | CU004 | 2026-11-27 | 2026-11-24 | C02 | 500 |
| SO0007 | CU008 | 2026-11-27 | 2026-11-24 | C02 | 500 |

**Finding.** Fact: 8 open orders (SO0001-SO0008), all at PL01, need 8,000 C01 and 4,000 C02. Consequence: the exposure is concentrated in one plant and two components; other plants are out of scope.

## AQ2. How much of the stock on hand is really usable, and what confirmed inbound exists?

```sql
SELECT i.component_id, i.on_hand_pieces AS on_hand, i.reserved_elsewhere_pieces AS reserved, i.quarantine_pieces AS quarantine,
       i.on_hand_pieces-i.reserved_elsewhere_pieces-i.quarantine_pieces AS free,
       s.inbound_id, s.quantity_pieces AS inbound_qty, s.expected_arrival_date, s.status
FROM inventory i LEFT JOIN inbound_shipments s USING(plant_id, component_id)
WHERE i.plant_id='PL01' AND i.component_id IN ('C01','C02') ORDER BY i.component_id
```

| component_id | on_hand | reserved | quarantine | free | inbound_id | inbound_qty | expected_arrival_date | status |
|---|---|---|---|---|---|---|---|---|
| C01 | 1400 | 150 | 50 | 1200 | INB001 | 800 | 2026-11-05 | CONFIRMED |
| C02 | 700 | 100 | 0 | 600 | INB002 | 400 | 2026-11-05 | CONFIRMED |

**Finding.** Fact: free stock is 1,200 C01 and 600 C02 (not 1,400 and 700 on hand); confirmed inbound of 800 and 400 arrives 5 Nov. Consequence: shortfall is 6,000 C01 and 3,000 C02; using on-hand stock would understate it.

## AQ3. Which offers fall on or after the 15 Nov tariff date, by import date?

```sql
SELECT o.offer_id, o.supplier_id, s.country_code AS origin, o.component_id, o.mode, o.import_date, o.expected_arrival_date,
       o.price_per_quote_unit AS price, o.freight_per_piece_inr AS freight,
       CASE WHEN s.country_code='CN' AND o.import_date>='2026-11-15' THEN 0.2 ELSE 0 END AS tariff_rate
FROM supplier_offers o JOIN suppliers s USING(supplier_id)
WHERE o.plant_id='PL01' AND o.component_id IN ('C01','C02') ORDER BY o.component_id, o.offer_id
```

| offer_id | supplier_id | origin | component_id | mode | import_date | expected_arrival_date | price | freight | tariff_rate |
|---|---|---|---|---|---|---|---|---|---|
| OF001 | S01 | CN | C01 | REGULAR | 2026-11-17 | 2026-11-18 | 500.0 | 30.0 | 0.2 |
| OF002 | S01 | CN | C01 | EXPEDITE | 2026-11-11 | 2026-11-12 | 500.0 | 100.0 | 0 |
| OF003 | S02 | VN | C01 | REGULAR | 2026-11-15 | 2026-11-16 | 550.0 | 40.0 | 0 |
| OF004 | S03 | IN | C01 | REGULAR | 2026-11-10 | 2026-11-10 | 600.0 | 15.0 | 0 |
| OF005 | S01 | CN | C02 | REGULAR | 2026-11-17 | 2026-11-18 | 200.0 | 20.0 | 0.2 |
| OF006 | S04 | IN | C02 | REGULAR | 2026-11-11 | 2026-11-11 | 235.0 | 15.0 | 0 |

**Finding.** Fact: only S01's regular offers (OF001, OF005) attract the 20% tariff; OF002 (CN, expedited) imports on 11 Nov and does not. Consequence: the import date, not the supplier's country or the shipping label alone, decides the cost.

## AQ4. What do supplier messages claim compared with confirmed capacity?

```sql
SELECT m.message_id, m.supplier_id, m.body, c.spare_pieces AS confirmed_spare, c.as_of
FROM supplier_messages m JOIN supplier_capacity c USING(supplier_id)
WHERE m.supplier_id IN ('S01','S02','S03','S04') ORDER BY m.message_id
```

| message_id | supplier_id | body | confirmed_spare | as_of |
|---|---|---|---|---|
| MSG001 | S02 | We can provide 2500 pieces in the November window. This is total spare capacity, not per order. | 2500 | 2026-11-02T08:00:00+05:30 |
| MSG002 | S02 | We might accommodate 6000 pieces if our other customer cancels. This is NOT confirmed. | 2500 | 2026-11-02T08:00:00+05:30 |
| MSG003 | S01 | Expedited offer OF002 has room for 1000 pieces; confirmed import date 11 November. Additional dispatch volume is unavailable. | 20000 | 2026-11-02T08:00:00+05:30 |
| MSG004 | S03 | Offer OF004 is approved for PL01. Available volume is 1800 pieces. | 1800 | 2026-11-02T08:00:00+05:30 |
| MSG005 | S04 | Offer OF006 supplies 3000 pieces at INR 235 plus INR 15 freight per piece. | 3000 | 2026-11-02T08:00:00+05:30 |

**Finding.** Contradiction: MSG002 says S02 'might accommodate 6000' and is NOT confirmed; confirmed spare is 2,500. Consequence: messages are evidence to explain, never capacity to plan on.

## AQ5. Is the supplier pool shared across offers?

```sql
SELECT o.supplier_id, count(*) AS offers, sum(o.offer_cap_pieces) AS sum_of_offer_caps, c.spare_pieces AS supplier_pool
FROM supplier_offers o JOIN supplier_capacity c USING(supplier_id)
WHERE o.plant_id='PL01' AND o.component_id IN ('C01','C02') GROUP BY o.supplier_id
```

| supplier_id | offers | sum_of_offer_caps | supplier_pool |
|---|---|---|---|
| S01 | 3 | 21000 | 20000 |
| S02 | 1 | 2500 | 2500 |
| S03 | 1 | 1800 | 1800 |
| S04 | 1 | 3000 | 3000 |

**Finding.** Fact: S01 has three offers whose caps add to more than its single pool of 20,000. Consequence: checking each offer cap alone can over-commit a supplier; the validator aggregates by supplier.

## Facts, assumptions, unknowns

- **Facts:** the query results above; the policy notice sets 20% on CN-origin HS 8542 from 15 Nov.
- **Assumptions:** calendar-day production durations; reservations belong to commitments outside the open orders; offer import and arrival dates are fixed.
- **Unknowns:** whether S02 can exceed 2,500; how long supplier quotes hold beyond 6 Nov; any costs not modelled (GST, insurance, storage).

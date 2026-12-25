"""Data-audit queries for problem identification. Runs on the untouched seed snapshot; writes evidence/audit_queries.md."""
import sqlite3
from pathlib import Path
ROOT = Path(__file__).resolve().parent.parent
con = sqlite3.connect((ROOT / "seed" / "setuforge_operations.db").as_uri() + "?mode=ro", uri=True)

Q = [
("AQ1", "Which open orders are exposed to the tariff, and by how much?",
"""SELECT o.order_id, o.customer_id, o.due_date, date(o.due_date, '-'||p.production_days||' days') AS production_deadline,
       b.component_id, l.quantity*b.pieces_per_product AS pieces
FROM sales_orders o JOIN sales_order_lines l USING(order_id) JOIN plants p USING(plant_id)
JOIN bom b USING(product_id) JOIN components c USING(component_id)
WHERE o.status='OPEN' AND c.hs_code='8542'
ORDER BY b.component_id, production_deadline, o.order_id""",
"Fact: 8 open orders (SO0001-SO0008), all at PL01, need 8,000 C01 and 4,000 C02. Consequence: the exposure is concentrated in one plant and two components; other plants are out of scope."),
("AQ2", "How much of the stock on hand is really usable, and what confirmed inbound exists?",
"""SELECT i.component_id, i.on_hand_pieces AS on_hand, i.reserved_elsewhere_pieces AS reserved, i.quarantine_pieces AS quarantine,
       i.on_hand_pieces-i.reserved_elsewhere_pieces-i.quarantine_pieces AS free,
       s.inbound_id, s.quantity_pieces AS inbound_qty, s.expected_arrival_date, s.status
FROM inventory i LEFT JOIN inbound_shipments s USING(plant_id, component_id)
WHERE i.plant_id='PL01' AND i.component_id IN ('C01','C02') ORDER BY i.component_id""",
"Fact: free stock is 1,200 C01 and 600 C02 (not 1,400 and 700 on hand); confirmed inbound of 800 and 400 arrives 5 Nov. Consequence: shortfall is 6,000 C01 and 3,000 C02; using on-hand stock would understate it."),
("AQ3", "Which offers fall on or after the 15 Nov tariff date, by import date?",
"""SELECT o.offer_id, o.supplier_id, s.country_code AS origin, o.component_id, o.mode, o.import_date, o.expected_arrival_date,
       o.price_per_quote_unit AS price, o.freight_per_piece_inr AS freight,
       CASE WHEN s.country_code='CN' AND o.import_date>='2026-11-15' THEN 0.2 ELSE 0 END AS tariff_rate
FROM supplier_offers o JOIN suppliers s USING(supplier_id)
WHERE o.plant_id='PL01' AND o.component_id IN ('C01','C02') ORDER BY o.component_id, o.offer_id""",
"Fact: only S01's regular offers (OF001, OF005) attract the 20% tariff; OF002 (CN, expedited) imports on 11 Nov and does not. Consequence: the import date, not the supplier's country or the shipping label alone, decides the cost."),
("AQ4", "What do supplier messages claim compared with confirmed capacity?",
"""SELECT m.message_id, m.supplier_id, m.body, c.spare_pieces AS confirmed_spare, c.as_of
FROM supplier_messages m JOIN supplier_capacity c USING(supplier_id)
WHERE m.supplier_id IN ('S01','S02','S03','S04') ORDER BY m.message_id""",
"Contradiction: MSG002 says S02 'might accommodate 6000' and is NOT confirmed; confirmed spare is 2,500. Consequence: messages are evidence to explain, never capacity to plan on."),
("AQ5", "Is the supplier pool shared across offers?",
"""SELECT o.supplier_id, count(*) AS offers, sum(o.offer_cap_pieces) AS sum_of_offer_caps, c.spare_pieces AS supplier_pool
FROM supplier_offers o JOIN supplier_capacity c USING(supplier_id)
WHERE o.plant_id='PL01' AND o.component_id IN ('C01','C02') GROUP BY o.supplier_id""",
"Fact: S01 has three offers whose caps add to more than its single pool of 20,000. Consequence: checking each offer cap alone can over-commit a supplier; the validator aggregates by supplier."),
]

out = ["# Data audit queries", "", "Source: `seed/setuforge_operations.db` (snapshot 2 Nov 2026 09:00 IST, read-only). Regenerate with `python scripts/audit_queries.py`.", ""]
for qid, title, sql, finding in Q:
    cur = con.execute(sql)
    cols = [d[0] for d in cur.description]
    rows = cur.fetchall()
    out += [f"## {qid}. {title}", "", "```sql", sql, "```", "", "| " + " | ".join(cols) + " |", "|" + "---|" * len(cols)]
    out += ["| " + " | ".join(str("" if v is None else v).replace("|", "/") for v in r) + " |" for r in rows]
    out += ["", f"**Finding.** {finding}", ""]
    print(qid, len(rows), "rows")
out += ["## Facts, assumptions, unknowns", "",
"- **Facts:** the query results above; the policy notice sets 20% on CN-origin HS 8542 from 15 Nov.",
"- **Assumptions:** calendar-day production durations; reservations belong to commitments outside the open orders; offer import and arrival dates are fixed.",
"- **Unknowns:** whether S02 can exceed 2,500; how long supplier quotes hold beyond 6 Nov; any costs not modelled (GST, insurance, storage)."]
(ROOT / "evidence" / "audit_queries.md").write_text("\n".join(out) + "\n", encoding="utf-8")

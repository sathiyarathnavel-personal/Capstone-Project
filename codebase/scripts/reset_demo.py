"""Clear app state (plans, approvals, reservations, notifications, claims, chat) before a demo. Seed tables are untouched.
The audit trace and model-usage ledger are kept. Requires --yes.
  python scripts/reset_demo.py --yes
"""
import os, sys
from pathlib import Path
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
if (ROOT / ".env").exists():
    for l in (ROOT / ".env").read_text(encoding="utf-8-sig").splitlines():
        l = l.strip()
        if l and not l.startswith("#") and "=" in l:
            k, v = l.split("=", 1); os.environ.setdefault(k.strip(), v.strip().strip("\"'"))
from setuforge.store import Store

if "--yes" not in sys.argv:
    sys.exit("This deletes all plans and decisions in the configured database. Re-run with --yes.")
st = Store()
with st.tx(write=True) as t:
    for tb in ("notifications", "approvals", "reservations", "plans", "evidence_claims", "chat_messages", "settings"):
        t.x(f"DELETE FROM {tb}")
print("demo state cleared in", st.mode)

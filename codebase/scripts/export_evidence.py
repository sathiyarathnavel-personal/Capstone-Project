"""Export evidence from the live app DB: scenario results, trace.jsonl, model_usage.csv, notification receipts (redacted)."""
import csv, json, sys
from pathlib import Path
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from setuforge.store import Store  # noqa: E402
from harness import scenarios  # noqa: E402

out = ROOT / "evidence"
out.mkdir(exist_ok=True)
import contextlib, io
with contextlib.redirect_stdout(io.StringIO()):
    scenarios.run_all(out)
st = Store()
with st.tx() as t:
    usage = t.q("SELECT * FROM model_usage ORDER BY ts")
    trace = t.q("SELECT * FROM trace_events ORDER BY ts")
    notes = t.q("SELECT notif_id,plan_id,recipient_alias,status,attempts,provider,provider_mode,provider_request_id,last_error,created_at,updated_at FROM notifications")
if usage:
    with open(out / "model_usage_app.csv", "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=list(usage[0])); w.writeheader(); w.writerows(usage)
(out / "app_trace.jsonl").write_text("\n".join(json.dumps(r, default=str) for r in trace), encoding="utf-8")
(out / "live_integration_receipts").mkdir(exist_ok=True)
(out / "live_integration_receipts" / "notifications_redacted.json").write_text(json.dumps(notes, indent=1, default=str), encoding="utf-8")
print("exported to", out)

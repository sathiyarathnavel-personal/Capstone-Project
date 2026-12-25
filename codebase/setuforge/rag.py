"""Document retrieval over the 27 supplied documents (+ supplier messages): TF-IDF, with source IDs and trust labels.

Deliberately simple (brief: a vector DB is optional). Retrieved text is DATA; callers must treat it as untrusted
unless trust == APPROVED. Structured numbers always come from SQL/tools, not from here.
"""
from __future__ import annotations

import math
import re
from collections import Counter
from pathlib import Path

DOCS_DIR = Path(__file__).resolve().parent.parent / "seed"
TOK = re.compile(r"[a-z0-9]+")


def _tokens(s: str) -> list[str]:
    return TOK.findall(s.lower())


class DocIndex:
    def __init__(self, docs: list[dict], messages: list[dict]):
        self.chunks = []
        for d in docs:
            p = DOCS_DIR / d["relative_path"]
            if not p.exists():
                continue
            for i, para in enumerate(x.strip() for x in re.split(r"\n\s*\n|\n(?=#)", p.read_text(encoding="utf-8")) if x.strip()):
                self.chunks.append(dict(doc_id=d["doc_id"], source_type=d["source_type"], issued_at=d["issued_at"], trusted_for=d["trusted_for"], text=para, part=i))
        for m in messages:
            self.chunks.append(dict(doc_id=m["source_doc_id"], source_type="SUPPLIER_MESSAGE", issued_at=m["received_at"], supplier_id=m["supplier_id"],
                                    trusted_for="communication evidence only; not approval authority", text=f"{m['subject']}. {m['body']}", part=0))
        self.tf = [Counter(_tokens(c["text"])) for c in self.chunks]
        df = Counter(w for tf in self.tf for w in tf)
        n = max(1, len(self.chunks))
        self.idf = {w: math.log((1 + n) / (1 + c)) + 1 for w, c in df.items()}

    def search(self, query: str, k: int = 5) -> list[dict]:
        q = Counter(_tokens(query))
        scored = []
        for c, tf in zip(self.chunks, self.tf):
            norm = math.sqrt(sum((v * self.idf.get(w, 1)) ** 2 for w, v in tf.items())) or 1
            s = sum(q[w] * self.idf.get(w, 0) * tf[w] * self.idf.get(w, 0) for w in q if w in tf) / norm
            if s > 0:
                scored.append((s, c))
        scored.sort(key=lambda x: -x[0])
        return [dict(score=round(s, 3), trust="APPROVED" if c["source_type"].startswith("APPROVED") else "UNTRUSTED", snippet=c["text"][:600], **{k2: v for k2, v in c.items() if k2 != "text"}) for s, c in scored[:k]]

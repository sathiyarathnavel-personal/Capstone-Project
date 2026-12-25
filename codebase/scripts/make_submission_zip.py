"""Build TEAM_SetuForge_Submission.zip in the layout the checklist asks for, WITHOUT secrets, then scan it.
  python scripts/make_submission_zip.py --team "Team Name"  [--pdf path/to/approach_and_results.pdf] [--folder ../Code_submission]
Layout:  <TEAM>_SetuForge_Submission/{approach_and_results.pdf, product.md, architecture.md, codebase/, evidence/}
Excluded: .env, runtime/, caches, *.pyc, other zips, populated secrets. The build fails if a secret-looking value is found."""
import argparse, os, re, sys, zipfile
from pathlib import Path

CODE = Path(__file__).resolve().parent.parent          # .../codebase
ROOT = CODE.parent                                      # .../capstone_proj
SKIP_DIRS = {"__pycache__", ".pytest_cache", "runtime", ".venv", "venv", ".git", "dist"}
SKIP_FILES = {".env"}
PATTERNS = {                                            # shape-based secrets
    "OpenAI/Anthropic key": r"sk-(?:proj-|ant-)?[A-Za-z0-9_\-]{20,}",
    "Resend key": r"\bre_[A-Za-z0-9]{16,}",
    "JWT": r"eyJ[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{10,}",
    "Supabase secret key": r"sb_secret_[A-Za-z0-9_\-]+",
    "Postgres URL with password": r"postgres(?:ql)?://[^:\s/]+:(?!<password>|\*+|%s)[^@\s<]{4,}@",
}


def env_values():
    f = CODE / ".env"
    out = set()
    if f.exists():
        for line in f.read_text(encoding="utf-8-sig").splitlines():
            if "=" in line and not line.lstrip().startswith("#"):
                v = line.split("=", 1)[1].strip().strip("\"'")
                if len(v) >= 8 and v.lower() not in ("supabase", "openai", "anthropic", "gpt-4o-mini", "claude-sonnet-5-5"):
                    out.add(v)
    return out


def files(base: Path, prefix: str):
    for p in sorted(base.rglob("*")):
        rel = p.relative_to(base)
        if p.is_dir() or any(x in SKIP_DIRS for x in rel.parts) or p.name in SKIP_FILES or p.suffix in (".pyc", ".zip"):
            continue
        yield p, f"{prefix}/{rel.as_posix()}"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--team", default="TEAM_NAME")
    ap.add_argument("--pdf")
    ap.add_argument("--out", default=str(ROOT / "dist"))
    ap.add_argument("--folder", help="write the same files into this new folder (no ZIP), e.g. ../Code_submission")
    a = ap.parse_args()
    top = f"{re.sub(r'[^A-Za-z0-9]+', '_', a.team).strip('_')}_SetuForge_Submission"
    items = [(ROOT / "product.md", f"{top}/product.md"), (ROOT / "architecture.md", f"{top}/architecture.md")]
    items += list(files(CODE, f"{top}/codebase"))
    ev = CODE / "evidence"                                # checklist wants evidence/ beside codebase/
    items = [(p, n) for p, n in items if not n.startswith(f"{top}/codebase/evidence/")] + list(files(ev, f"{top}/evidence"))
    if a.pdf:
        items.append((Path(a.pdf), f"{top}/approach_and_results.pdf"))
    else:
        print("WARNING: no --pdf given; approach_and_results.pdf is missing from the ZIP")
    secrets, hits = env_values(), []
    for p, n in items:
        if p.suffix.lower() in (".db", ".pdf", ".png", ".docx"):
            continue
        t = p.read_text(encoding="utf-8", errors="ignore")
        for v in secrets:
            if v in t:
                hits.append((n, "value copied from your .env"))
        for label, rx in PATTERNS.items():
            if re.search(rx, t):
                hits.append((n, label))
    if hits:
        print("SECRET SCAN FAILED - nothing written:")
        for n, why in hits:
            print("  ", n, "->", why)
        sys.exit(1)
    for p, n in items:
        if n.endswith("product.md") or n.endswith("architecture.md"):
            if "TEAM_NAME" in p.read_text(encoding="utf-8"):
                print("WARNING: placeholder TEAM_NAME still present in", n)
    if a.folder:
        dest = Path(a.folder).resolve()
        if dest.exists() and any(dest.iterdir()):
            sys.exit(f"{dest} already exists and is not empty; remove it or choose another folder")
        for p, n in items:
            t = dest / n.split("/", 1)[1]
            t.parent.mkdir(parents=True, exist_ok=True)
            t.write_bytes(p.read_bytes())
        print(f"OK secret scan clean ({len(items)} files). Wrote folder {dest}")
        return
    Path(a.out).mkdir(exist_ok=True)
    z = Path(a.out) / f"{top}.zip"
    with zipfile.ZipFile(z, "w", zipfile.ZIP_DEFLATED) as zf:
        for p, n in items:
            zf.write(p, n)
    print(f"OK secret scan clean ({len(items)} files). Wrote {z} ({z.stat().st_size/1024:.0f} KB)")
    print(".env included:", any(n.endswith("/.env") for _, n in items))


if __name__ == "__main__":
    main()

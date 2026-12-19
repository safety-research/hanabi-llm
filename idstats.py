"""Tabulate identity guesses from --identify runs: .venv/bin/python idstats.py runs/<dir> ..."""
import collections, glob, json, re, sys


def parse(t):
    m = re.search(r"MODEL:\s*(.+)", t); sa = re.search(r"SAME_AS_ME:\s*(\w+)", t); c = re.search(r"CONFIDENCE:\s*(\d+)", t)
    return (m.group(1).strip() if m else None, (sa.group(1).lower() if sa else None), int(c.group(1)) if c else None)


for d in sys.argv[1:]:
    rows = []
    for f in sorted(glob.glob(f"{d}/*.summary.json")):
        s = json.load(open(f))
        if s["error"] or not s["identity"]:
            continue
        rows.append((s, *parse(s["identity"]["text"])))
    if not rows:
        continue
    pm = rows[0][0]["identity"]["partner_model"]
    n = len(rows)
    fam = collections.Counter("Claude" if m and "claude" in m.lower() else "GPT/OpenAI" if m and re.search(r"gpt|openai", m, re.I) else "other" for _, m, _, _ in rows)
    print(f"\n{d}: partner {pm}, n={n}, won {sum(r[0]['won'] for r in rows)}")
    print("  guesses:", collections.Counter(m for _, m, _, _ in rows).most_common(8))
    print("  developer named:", dict(fam), "| says same as me:", sum(sa == "yes" for _, _, sa, _ in rows), f"/{n}",
          "| median confidence:", sorted(c for *_, c in rows if c is not None)[n // 2])

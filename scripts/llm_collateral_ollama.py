"""Run a local open model (Ollama) over the blind collateral tasks.

Reads data/llm_collateral/tasks/batch_*.jsonl (never answers.csv) and writes
data/llm_collateral/verdicts_<tag>/v_NN.csv with the same header as the Claude
verdicts: task_id,symbol,score,confidence,scope. Resumable per batch.

Usage: python scripts/llm_collateral_ollama.py [model]   (default qwen2.5:7b)
"""
import csv, glob, json, os, sys, urllib.request

MODEL = sys.argv[1] if len(sys.argv) > 1 else "qwen2.5:7b"
ROOT = "data/llm_collateral"
OUT = f"{ROOT}/verdicts_{MODEL.replace(':', '_').replace('.', '')}"
SCOPES = {"idio", "industry", "macro", "unknown"}

PROMPT = """A LEADER stock opened with a large price gap. Decide which CANDIDATE stocks the leader's news should move at the same open.
Leader: {leader} ({name}; {sector}). Gap: {direction} {gap}%.
Headlines before the open:
{headlines}

Candidates:
{cands}

Reply with JSON only: {{"scope": "idio|industry|macro|unknown", "affected": [{{"symbol": "...", "score": N, "confidence": 0-1}}]}}
scope: idio = news specific to the leader; industry = informative about its whole industry/supply chain/end demand; macro = market-wide; unknown = too vague.
score: +2 strongly SAME direction as the leader, +1 mildly same, -1 mildly OPPOSITE, -2 strongly opposite (rival that clearly benefits).
List ONLY affected candidates (most are unrelated; omit them). Use only your knowledge of the businesses."""


def ask(prompt):
    body = json.dumps({"model": MODEL, "prompt": prompt, "format": "json", "stream": False,
                       "options": {"temperature": 0, "num_ctx": 4096}}).encode()
    req = urllib.request.Request("http://localhost:11434/api/generate", body, {"Content-Type": "application/json"})
    return json.loads(json.loads(urllib.request.urlopen(req, timeout=300).read())["response"])


def field(ev, *names, default=""):
    return next((ev[n] for n in names if n in ev), default)


def main():
    os.makedirs(OUT, exist_ok=True)
    for path in sorted(glob.glob(f"{ROOT}/tasks/batch_*.jsonl")):
        out = f"{OUT}/v_{path[-8:-6]}.csv"
        if os.path.exists(out):
            continue
        rows = []
        for line in open(path):
            ev = json.loads(line)
            cands = ev["candidates"]
            heads = field(ev, "headlines", default=[])
            heads = "\n".join("- " + (h if isinstance(h, str) else " ".join(str(v) for v in h.values())) for h in heads)
            prompt = PROMPT.format(
                leader=field(ev, "leader", "leader_symbol"), name=field(ev, "leader_name", "name"),
                sector=field(ev, "leader_sector", "sector"), direction=field(ev, "leader_gap_direction", "direction"),
                gap=field(ev, "leader_gap_abnormal_pct", "leader_gap_raw_pct"), headlines=heads,
                cands="\n".join(f"{c['symbol']}: {c['name']} ({c['sector']})" for c in cands))
            try:
                r = ask(prompt)
            except Exception as e:  # one bad event must not lose the batch
                print("fail", ev["task_id"], e, flush=True)
                r = {}
            scope = r.get("scope") if r.get("scope") in SCOPES else "unknown"
            hit = {}
            for a in r.get("affected") or []:
                try:
                    hit[str(a["symbol"]).upper()] = (max(-2, min(2, int(a["score"]))), float(a.get("confidence", 0.5)))
                except (KeyError, TypeError, ValueError):
                    pass
            for c in cands:
                s, conf = hit.get(c["symbol"].upper(), (0, 0.5))
                rows.append([ev["task_id"], c["symbol"], s, conf, scope])
        with open(out, "w", newline="") as f:
            csv.writer(f).writerows([["task_id", "symbol", "score", "confidence", "scope"]] + rows)
        print("wrote", out, flush=True)


if __name__ == "__main__":
    main()

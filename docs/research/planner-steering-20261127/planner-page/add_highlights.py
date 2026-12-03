"""Adds the marked passages (spikesN/highlights/*.json, LABEL-BRIEF-1203.md task 2) to run{N}.json as each call's
"hl": [{l0, l1, kind, note}] (line numbers of the call's thinking, as in its .txt file). Run after the run builders,
which rewrite run{N}.json. Usage: python add_highlights.py"""
import glob, json, os

OUT = os.path.dirname(os.path.abspath(__file__))
FOLDERS = {1: "spikes", 3: "spikes3", 5: "spikes5", 6: "spikes6", 7: "spikes7", 8: "spikes8", 9: "spikes9",
           10: "spikes10", 11: "spikes11", 12: "spikes12", 13: "spikes13", 14: "spikes14"}
KINDS = {"HEAD_SEARCH", "PLAN_DOUBT", "INSIGHT", "WRONG_BELIEF", "LOOP", "OTHER"}

for n, folder in FOLDERS.items():
    path = os.path.join(OUT, f"run{n}.json")
    run = json.load(open(path, encoding="utf-8"))
    marked, files = 0, 0
    for c in run["calls"]:
        c.pop("hl", None)
        hits = glob.glob(os.path.join(OUT, folder, "highlights", f"*call-{c['i']:03d}.json"))
        if not hits:
            continue
        files += 1
        j = json.JSONDecoder().raw_decode(open(hits[0], encoding="utf-8-sig").read().strip())[0]
        last = len((c.get("th") or "").split("\n"))
        hl = [{"l0": max(1, int(h["l0"])), "l1": min(last, int(h["l1"])), "kind": h["kind"] if h.get("kind") in KINDS else "OTHER",
               "note": h.get("note", "")} for h in j.get("highlights") or [] if int(h["l0"]) <= last]
        if hl:
            c["hl"] = sorted(hl, key=lambda h: h["l0"])
            marked += len(hl)
    json.dump(run, open(path, "w", encoding="utf-8"), ensure_ascii=False, separators=(",", ":"))
    print(f"run{n}: {files} highlight files, {marked} passages")

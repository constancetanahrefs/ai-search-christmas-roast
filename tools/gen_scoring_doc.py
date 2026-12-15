#!/usr/bin/env python3
"""Regenerate docs/SCORING.md from applications/_ai_search_score_tooltips.py (the in-report "How this is
calculated" texts). Run after changing any tooltip:  python3 tools/gen_scoring_doc.py"""
import importlib.util
import pathlib

ROOT = pathlib.Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("tt", ROOT / "applications/_ai_search_score_tooltips.py")
tt = importlib.util.module_from_spec(spec)
spec.loader.exec_module(tt)

NAMES = {"P1": "Share of voice in AI answers (25%)", "P2": "Actually recommended (20%)", "P3": "Consistency of what AI says (15%)",
         "P4": "Branded search demand + trend (10%)", "P5": "Technical readiness (10%, brand only, absolute)",
         "P6": "AI + direct visits (10%)", "P7": "Web mentions: web, Reddit, YouTube (10%)"}
out = ["# How the AI Search Score is calculated",
       "",
       "_Generated from `applications/_ai_search_score_tooltips.py` by `tools/gen_scoring_doc.py`. Do not edit by hand:_",
       "_change the tooltip (and the code) together, then regenerate._",
       "",
       "## Overall",
       "",
       "- Seven pillars, each 0–100. **Overall = Σ(pillar × weight) ÷ Σ(weights of the pillars that have data).**",
       "  Weights P1–P7 = 25 / 20 / 15 / 10 / 10 / 10 / 10 (`WEIGHTS` in `_ai_search_score_scoring.py`).",
       "- A pillar with too little data is shown as \"not available\", left out, and the other weights are scaled up.",
       "- P5 exists for the brand only, so competitors get a partial overall over six pillars.",
       "- Grade words on the rounded score: 80+ Leader, 65+ Strong, 45+ Average, 25+ Weak, below 25 Invisible.",
       "- Relative pillars (P1, P2, P3, and the share part of P6) compare with the best site in the set (leader = 100).",
       "  Absolute pillars (P4, P5, P6 volume, P7) use fixed log ceilings so scores mean the same across reports.",
       "- Small-sample guard: P1 and P2 are multiplied by min(1, subject answers ÷ 15) for every brand.",
       "- Ambiguous names: P1 and P7 counts are multiplied by the estimated name precision and marked \"scaled\".",
       ""]
for p in ["P1", "P2", "P3", "P4", "P5", "P6", "P7"]:
    out += [f"## {p} — {NAMES[p]}", ""]
    for line in tt.TT.get(f"{p}.pillar", []):
        out.append(f"1. {line}")
    out.append("")
    subs = [k for k in tt.TT if k.startswith(p + ".") and k != f"{p}.pillar"]
    if subs:
        out += ["<details><summary>Report sections for this pillar</summary>", ""]
        for k in subs:
            out.append(f"**{k.split('.', 1)[1]}**")
            out.append("")
            out += [f"- {line}" for line in tt.TT[k]]
            out.append("")
        out += ["</details>", ""]
rest = [k for k in tt.TT if not k[:2] in NAMES]
if rest:
    out += ["## Other sections", ""]
    for k in rest:
        out.append(f"**{k}**")
        out.append("")
        out += [f"- {line}" for line in tt.TT[k]]
        out.append("")
(ROOT / "docs/SCORING.md").write_text("\n".join(out))
print("wrote docs/SCORING.md")

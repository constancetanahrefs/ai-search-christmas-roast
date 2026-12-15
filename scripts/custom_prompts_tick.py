#!/usr/bin/env python3
"""Daily follow-up for custom-prompt Brand Radar reports. Idempotent; safe to run any time. Schedule it once a day (cron).

For every ass_custom_prompts row in running/chatgpt_done (PILOT_REPORT_ID in cprompts.py is count-only):
  reads custom answers per platform (ChatGPT, Google AI Overviews), stores the counts, and
  - after >=1 day: ChatGPT has answers -> turn ChatGPT polling off; AIO has answers -> turn AIO off
  - after 3 days with AIO still 0 -> turn AIO off, status no_aio
  - both off -> done (or no_aio)
WHY turn polling off: each platform x prompt x day is a paid "prompt check" from your monthly allowance.
Five prompts x 2 platforms daily = 10 checks/report/day; 50 reports left running burn ~15k checks/month.
Turning off = read the full report, then update it with everything kept except the two intervals.

Usage (from the repo root):
  python3 scripts/custom_prompts_tick.py            # all rows
  python3 scripts/custom_prompts_tick.py --dry-run  # read counts only, no turning off
  python3 scripts/custom_prompts_tick.py --sid 11   # one submission
Cron example (09:00 UTC daily):
  0 9 * * * cd /opt/ai-search-roast && .venv/bin/python scripts/custom_prompts_tick.py >> data/logs/tick.log 2>&1
"""
import argparse, json, os, sys
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from dotenv import load_dotenv  # noqa: E402
load_dotenv()
from applications import _ai_search_score_cprompts as cp  # noqa: E402

ap = argparse.ArgumentParser()
ap.add_argument("--dry-run", action="store_true")
ap.add_argument("--sid", type=int)
a = ap.parse_args()
res = cp.tick(a.sid, a.dry_run)
print(json.dumps(res, indent=1, default=str) if res else "nothing to check")

# AI Search Christmas Roast 🎄

A self-hosted **AI Search Score** app. Give it a brand's website and 3–5 competitors. It scores how visible the brand
is in AI search, and how well AI describes it, from 0 to 100 (Leader / Strong / Average / Weak / Invisible), across
seven pillars:

| | Pillar | Weight | Data |
|---|---|---|---|
| P1 | Share of voice in AI answers | 25% | Ahrefs Brand Radar (ChatGPT, Google AI Overviews) |
| P2 | Actually recommended | 20% | AI answers read by an LLM: Recommended / Mixed / Mentioned / Negative |
| P3 | Consistency of what AI says | 15% | LLM pulls out 6 facts per answer and measures agreement |
| P4 | Branded search demand + trend | 10% | Brand Radar search demand / Keywords Explorer |
| P5 | Technical readiness (brand only) | 10% | Ahrefs Site Audit health + AI Discoverability |
| P6 | AI + direct visits | 10% | Site Explorer traffic channels |
| P7 | Web mentions (web, Reddit, YouTube) | 10% | Brand Radar |

Each report has an overview, seven pillar sub-reports with charts, "how this is calculated" tooltips on every
number, raw data tables, a ZIP/CSV export and an optional password-protected public portal.

This is a blank-slate copy of an internal tool used on ~60 real brands in December 2026. No submission data ships.

## Quick start

```bash
git clone https://github.com/<owner>/ai-search-christmas-roast.git && cd ai-search-christmas-roast
python3 -m venv .venv && . .venv/bin/activate && pip install -r requirements.txt
createdb ai_search_roast
cp .env.example .env        # set DATABASE_URL, AHREFS_API_KEY, LLM_API_KEY
flask --app app run --port 8080
# open http://127.0.0.1:8080/
```
Full steps, checks and production setup: **[docs/INSTALL.md](docs/INSTALL.md)**.
An AI coding agent should start with **[AGENTS.md](AGENTS.md)**.

## Needs
- Python 3.11+, PostgreSQL 14+
- An **Ahrefs API key** on a plan with API access. Brand Radar is needed for P1–P4/P7, Traffic Analytics for full P6.
  A Site Audit project for each brand site for P5
- An **OpenAI-compatible LLM endpoint** (OpenRouter by default). ~$0.15–0.35 per report, hard cap $3

## How a report gets made

1. **Submit:** form, CSV import (column mapping saved per form) or manual entry.
2. **Clean up** (most important step): a reviewer fixes the domain, writes the brand's real **search names**
   ("Acme Genius", not "acmegenius"), marks ambiguous names and adds a context word, picks the country, and
   confirms competitors. A pre-flight check suggests fixes.
3. **Optional custom prompts:** brands with too few AI answers get a Brand Radar report with 5 prompts about them.
4. **Score** (`python -m applications.cli score <id>`, or the Score button): ~90 Ahrefs calls and ~1,500 LLM reads
   of AI answers, 10–15 minutes. Every API response and LLM reading is stored; re-scores reuse them.
5. **Enrich** (`python -m applications.cli enrich <snapshot>`): report extras (topics, cited domains,
   keywords, Site Audit issues, referrers, advice).
6. **Review** the report in the internal app, then **publish** to the portal (`scripts/publish_static.py`).

## Ahrefs backends

`AHREFS_BACKEND=api_v3` (default) uses the public REST API. Some data the original used has no public endpoint yet,
so on v3: **P7 is not available** (no Reddit/YouTube/web-mention totals), **P5 = Site Audit health only**, and
**P4 uses Keywords Explorer volume** instead of Brand Radar's brand-query demand. Missing pillars are dropped and
the weights re-normalised; reports say so. `AHREFS_BACKEND=connector` talks to a capability proxy that exposes
everything. Endpoint-by-endpoint map: **[docs/AHREFS_API.md](docs/AHREFS_API.md)**.

## Docs

| | |
|---|---|
| [docs/INSTALL.md](docs/INSTALL.md) | install, smoke test, production, portal, troubleshooting |
| [docs/SCORING.md](docs/SCORING.md) | every formula, step by step (generated from the in-app tooltips) |
| [docs/DECISIONS.md](docs/DECISIONS.md) | why the weights, thresholds and rules are what they are |
| [docs/AHREFS_API.md](docs/AHREFS_API.md) | Ahrefs calls: v3 endpoints, costs, filter syntax, gaps |
| [docs/DATA.md](docs/DATA.md) | tables, caching, storage size, safe pruning |
| [docs/LESSONS.md](docs/LESSONS.md) | **mistakes made while building this and the rules that prevent them** |

## Layout

```
app.py                      Flask entry point (internal app at /applications/ai_search_score/)
config.py                   every setting, read from the environment
applications/
  ai_search_score.py        routes: queue, cleanup, import, scores, reports, exports, jobs
  cli.py                    score / enrich / advice entry points (use these, never run modules directly)
  _ai_search_score_scoring.py   the pipeline: fetch → LLM → P1–P7 → overall
  _ai_search_score_enrich.py    report extras after scoring
  _ai_search_score_p7sample.py  P7 "is this really the brand?" precision
  _ai_search_score_cprompts.py  Brand Radar custom prompts
  _ai_search_score_checks.py    cleanup checks: squashed names, name precision, competitor strength, country fit
  _ai_search_score_report.py    report data layer (reads stored data only)
  _ai_search_score_pages.py / _render.py / _extras_ui.py / _rawx.py   report HTML
  _ai_search_score_tooltips.py  "how this is calculated" texts (keep in sync with formulas)
  _ai_search_score_tags.py      fixed P3 tag vocabularies
  _ai_search_score_models.py    tables (+ more in _scoring.py)
src/                        portable infrastructure: db.py, llm.py, connectors.py, ahrefs_v3.py, schemas.py
templates/ai_search_score/  Jinja templates (Tailwind via CDN)
scripts/                    custom_prompts_tick.py (daily cron), publish_static.py (to the portal)
public_site/                optional password portal (separate Flask app + database)
tests/                      smoke tests (no network)
tools/gen_scoring_doc.py    regenerates docs/SCORING.md
```

## Tests

```bash
createdb ai_search_roast_test
DATABASE_URL=postgresql+psycopg2://localhost/ai_search_roast_test pytest -q
```

## Status and limits
- Built in ~one week as an internal tool; the code works but carries known debts (see LESSONS section C):
  report pages take ~1 s, no job queue, broad exception handling, and the internal app has no login.
- Scores are **relative to the competitors named**. They describe what Ahrefs' indexes and models show, not
  observed clicks.

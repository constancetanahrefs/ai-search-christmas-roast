# Instructions for AI coding agents

You're working on a Flask + PostgreSQL app that scores brands' AI-search visibility with Ahrefs data and an LLM.
Read this file fully before doing anything.

## To install it
Follow `docs/INSTALL.md` top to bottom. Every step has a check; don't skip checks. You'll need three values
from the human: `DATABASE_URL` (or permission to create a local database), `AHREFS_API_KEY`, `LLM_API_KEY`.
Ask for them; never invent or hardcode keys. Never commit `.env`.

Install is done when:
1. `curl -s localhost:8080/healthz` returns `{"ok": true ...}`
2. `pytest -q` passes against a throwaway `*_test` database
3. (if the human approves spending ~a few hundred API units and a few cents) the smoke test in INSTALL §6
   produces a report.

## Rules that matter here
1. **Entry points:** run scoring with `python -m applications.cli score|enrich|advice`. Never run
   `python -m applications._ai_search_score_*` (double-imports models → "Table already defined").
2. **All Ahrefs calls go through `src/connectors.invoke()`** (or `run.ah()` inside a scoring/enrichment run,
   which adds the same-day cache and stores the raw response). Don't post to Ahrefs directly.
3. **Don't invent API mappings.** If a v3 endpoint is missing, make the capability raise `ConnectorError`
   (`unsupported`) so the pillar shows "not available". Check field names against
   `https://docs.ahrefs.com/openapi.json`; v3 400 errors list the valid fields.
4. **Formulas, weights and thresholds are product decisions** (`docs/DECISIONS.md`). Don't change them without the
   human's approval. When one changes: update the code, the tooltip in `_ai_search_score_tooltips.py`, run
   `python3 tools/gen_scoring_doc.py`, and add a dated line to DECISIONS.md, all in the same change.
5. **Money:** every scoring run spends Ahrefs units and LLM dollars. Use `ANSWER_POOL=10` for tests. Run one
   scoring job at a time. Don't loop scoring over all submissions without asking.
6. **Database:** PostgreSQL only. `create_all()` adds tables, never columns: write an `ALTER TABLE` into
   `migrations/` for schema changes. Never run aggregate queries over the big JSON columns
   (`ass_api_calls.response`, `ass_answers.response`) on a shared server.
7. **Missing data is not zero.** A pillar without enough data is dropped and weights re-normalise; keep it that way.
8. **No writes on GET.** Empty selections mean "nothing", never "all".

## Where things are
See the Layout section in `README.md`. The scoring pipeline (`applications/_ai_search_score_scoring.py`):
`score_submission()` → `_score()` runs, in order, `p1_counts()` (P1 counts), `fetch_pools()` (answer pools),
`extract_all()` (LLM readings, reusing earlier ones), P2/P3 (`p3_cells()`, `p3_site()`), `pillar_p4()` … `pillar_p7()`,
then the overall with `WEIGHTS`. `Run` holds the snapshot, the call cache (`run.ah()`) and the LLM budget.

## Before you finish any change
- `pytest -q` passes.
- If you touched scoring: re-score one existing submission and compare with its previous snapshot; explain
  every score that moved.
- Read `docs/LESSONS.md` if you touched Ahrefs calls, LLM prompts, scoring or batch jobs.

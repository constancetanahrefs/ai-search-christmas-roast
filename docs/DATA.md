# Data: what's stored, where, and how to keep it healthy

PostgreSQL only (JSON columns, `ILIKE` and JSON path expressions are used). All tables start with `ass_` and
are created on startup by `Base.metadata.create_all()` (it only creates missing tables).

## Tables

**Input and cleanup**
| Table | One row per | Notes |
|---|---|---|
| `ass_submissions` | website to score | brand, domain, `search_names` (1-3), `ambiguous`, `category` (context word), `country` / `worldwide`, `site_audit_project_id`, status new → cleaned → ready |
| `ass_competitors` | competitor of a submission | same name fields; `is_alternative` = parked, not scored (max 5 active) |
| `ass_imports`, `ass_mapping_profiles` | uploaded CSV / saved column mapping | CSV kept in the DB, not on disk |
| `ass_suggestions`, `ass_verdicts` | suggested fix / pre-flight verdict | `safe`, `caveats`, `weak`, `fix` |
| `ass_jobs` | small background job (country detection, custom-prompt setup) | polled by the UI |
| `ass_check_runs`, `ass_check_probes` | cleanup checks: last run per submission; per-brand probe cache (7 days) | traffic by country, name volume, AI counts, LLM precision |
| `ass_custom_prompts` | custom-prompt Brand Radar report per submission | report id, country, prompts, answer counts, when each platform was turned off |

**Scoring (one snapshot = one scoring run)**
| Table | Notes |
|---|---|
| `ass_snapshots` | status running / done / error / superseded; `result` JSON holds every pillar, sub-score, flag and note; LLM + Ahrefs call counters |
| `ass_api_calls` | **every Ahrefs response, raw**: cap, args, `args_hash`, `day`, status, error. Doubles as the same-day cache. Enrichment runs store theirs under the NEGATIVE snapshot id |
| `ass_answers` | every AI answer in the pools: platform, source (model or `custom`), question, response text, `resp_hash`, search volume, `extract` (the LLM reading) |
| `ass_snapshot_extras` | report-only modules per snapshot (topics, cited domains, keywords, Site Audit issues, advice); `_run` = enrichment status |
| `ass_categories`, `ass_tag_map`, `ass_tag_cache` | P3 tagging: shared category list + per-value tag cache (makes P3 deterministic) |
| `ass_p7_items`, `ass_p7_samples`, `ass_p7_judge` | P7 sample items per brand/source and the LLM "is this really the brand?" judgements (precision) |
| `ass_report_cache` | cached report computations (quote clusters, cited pages) per snapshot |
| `ass_blog_articles` | optional library of advice articles for "Top priorities" (empty by default) |

## How saving works (and why)

1. **Raw first.** `Run.ah()` hashes `cap + sorted(args)`; if an OK row with that hash exists for today, it
   returns it (no units spent). Otherwise it calls Ahrefs (3 tries; stops early on auth/quota/invalid-args) and
   stores the response or the error. Every number in a report can be traced back to a stored response.
2. **Answers are stored once per snapshot** with their LLM reading in `extract`. A re-score reads earlier
   snapshots' readings keyed by site + question + `resp_hash`, so unchanged answers aren't re-read
   (~$0.35 → ~$0.01 per re-score).
3. **The snapshot `result` is the source for reports.** Report pages and exports never call Ahrefs; they read
   the snapshot, its answers, its extras and the stored API calls.
4. **The public portal gets copies.** `scripts/publish_static.py` renders the pages and writes them into a
   separate database (`pub_*` tables). The portal never reads the internal tables.

## Size and pruning

Expect ~6 MB per scored report (mostly answer text + raw responses). Raw responses are the bigger half.

Safe pruning (keeps every score and reading, and re-score reuse):

```sql
-- keep the latest 2 finished snapshots per submission + anything not finished; never touch custom-prompt answers
WITH keep AS (
  SELECT id FROM (SELECT id, row_number() OVER (PARTITION BY submission_id ORDER BY id DESC) rn
                  FROM ass_snapshots WHERE status='done') x WHERE rn <= 2
  UNION SELECT id FROM ass_snapshots WHERE status NOT IN ('done','superseded','error'))
UPDATE ass_answers SET response = ''
WHERE source <> 'custom' AND response <> '' AND resp_hash IS NOT NULL
  AND snapshot_id NOT IN (SELECT id FROM keep);
VACUUM FULL ANALYZE ass_answers;   -- needs a lock; run off-hours
```
Back the text up first (`COPY (SELECT id, snapshot_id, resp_hash, response FROM ass_answers WHERE ...) TO STDOUT
WITH CSV HEADER | gzip`). Do not prune `source='custom'` rows: once a custom-prompt report's polling is turned off,
Brand Radar stops returning those answers and later re-scores read them from older snapshots.

## Schema changes

`create_all()` never alters existing tables. For a new column on an existing table, run it yourself:
```sql
ALTER TABLE ass_answers ADD COLUMN IF NOT EXISTS resp_hash varchar(64);
```
then backfill. Write the statement into a dated file under `migrations/` so other installs can repeat it.

## Queries to avoid

Never aggregate the big JSON columns across many rows on a shared server (`array_agg(response::text)`
over `ass_api_calls`): it made Postgres run out of memory during development. Use `pg_column_size()` for sizes,
and `LIMIT` with `left(col::text, 500)` to look at samples.

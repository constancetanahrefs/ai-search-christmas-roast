# Lessons learned: what went wrong while building this, and how not to repeat it

Read this before you change scoring code or add an Ahrefs call. Each entry gives what happened,
why it was wrong, and the rule that now prevents it. Grouped by area. "Connector" means the
capability-id layer the app was first built on (`ahrefs_brand_radar.ai_responses_results` etc.);
"v3" means the public REST API at `https://api.ahrefs.com/v3`.

---

## A. Ahrefs API: calling it wrong

### A1. Large responses came back "empty" (truncation)
**What happened.** Big connector results (a 200-row answer pool, a 189-country table) are written
to a file and the inline `records` list is empty, with `_truncated: true` and `_full_payload_path`.
Code that read `result["records"]` silently got 0 rows, so a pillar looked like "no data".
**Rule.** Always go through `src/connectors.invoke()`, which re-reads `_full_payload_path`. Never
hand-roll a `requests.post` to the connector. On v3 there is no truncation, but there is a
`limit` (max 1000 for AI responses), so the same principle applies: "0 rows" must be checked
against the total before you trust it.

### A2. `report_id` is NOT a scope filter on AI responses
**What happened.** Passing only a saved Brand Radar `report_id` returned workspace-wide answers
with `matched_brands=[]`; brand counts were nonsense.
**Rule.** Always send the brand/competitor entities inline (`report.brands` on the connector,
`brands`/`competitors` on v3). Use `report_id` only to read that report's *custom prompts*
(`queries_dataset_filter=only_custom_queries` / v3 `prompts=custom`).

### A3. Custom-prompt reads 500 when the report has no custom prompts
`only_custom_queries` on a report without prompts returns a 500 InternalError, not an empty list.
Check the report has prompts first; treat that 500 as "none".

### A4. Mixing AI Overviews families in one call fails
`google_ai_overviews` (tracker index) and `google_ai_overviews_keywords` (older keyword index)
are different families; one call can't mix them. The app counts each separately and adds them up
for the AI Overviews platform. The two indexes share almost no questions (0 overlap in tests),
and the keyword index has 5-25x the volume.

### A5. `date="latest"` is per question, not per day
"latest" returns the most recent answer *for each question*, which spans months. There is no
date-range filter. To compare periods ("drift"), fetch an explicit old snapshot date and the
latest, and compare those two sets.

### A6. Brand Radar counts for common-word names are hugely inflated
**What happened.** A competitor with a three-letter common-word name matched a stock phrase in everyday
English (think "status quo"): ~22,000 AI mentions and ~58 million web mentions, so it scored 92 (Leader). Only
25% of its matching AI answers were really about the brand. Names that are ordinary words in another language,
generic phrases ("Home solutions") and place names had the same problem.
**Rule.** Every site has `search_names` + an `ambiguous` flag + a `category` context word.
Ambiguous names require the context word in the answer text. And the scoring estimates
**name precision** from the stored answer sample (share of matching answers an LLM judges to be
about this brand) and multiplies the P1 and P7 counts by it, flagged as "scaled" in the report.
Do the name cleanup *before* scoring; it's the single biggest quality lever.

### A7. Concatenated names miss everything
A two-word brand searched as its one-word domain ("Acmegenius" instead of "Acme Genius") got 4 AI answers
instead of hundreds. Domains are not brand names. Cleanup must turn `acmegenius.com` into "Acme Genius",
and keep `&` spellings ("Smith & Jones").

### A7b. Squashed names, thin countries and country fit (17 Dec)
- **Mashed names**: names that are just the domain stem with no spaces ("Judithstoop", "Emesweddings") are common
  in imported data, and a person's name searched as one word finds almost nothing. Detect "no space + equals or
  contains the domain stem" and propose the spaced form from the site's title / og:site_name; one click accepts it.
  Don't flag a name that is genuinely one word: only propose when the spaced form differs.
- **Zero in the report country does not mean a bad name.** A small country (Serbia) can have 0 AI answers for every
  brand while the same names have thousands worldwide (often about something else: "Ra" is a sun god, not a
  club-music site). Count in the country first, then worldwide, and judge the sample answers on the worldwide set.
- **Country fit**: the report country should be where the brands' traffic is. Compare each brand's top
  organic-traffic country with the report country; if most are elsewhere, suggest that country or Worldwide.
  Use one probe per brand (traffic by country, name volume, AI counts) for all four checks so cost stays ~4 calls.
- The public API v3 returns at most `limit` rows and reports that as the total: when a sample call comes back
  full, make a separate `limit=0` count call.

### A8. Entity order in multi-entity responses is NOT your input order
Brand Radar `topics_results` returned `mentions_by_entity` in its own order; shares were
attributed to the wrong brands for a day. **Rule:** match entities by name/URL, never by index,
unless the endpoint documents order (search-demand timelines do keep input order, and drop
entities with no data, so `entities` can be SHORTER than the input).

### A9. Tag fields are numeric ids
`ai_responses_results` rows carry `tags` as numeric ids ('7021'). Only the custom-queries export
returns human tag names. Join on prompt text if you need labels.

### A10. The country fields differ by endpoint
Brand Radar uses lowercase ISO codes (`us`); Traffic/Site Explorer breakdowns return upper case
(`US`). Normalise to lowercase at the boundary.

### A11. Traffic numbers: two different things called "traffic"
`traffic_breakdown`/`traffic-channels` are **all-channel visit estimates** (Traffic Analytics):
direct, search, referral, llm... `metrics`/`organic_traffic` are **organic search** estimates
from rankings. P6 uses the first (AI + direct visits). Don't mix them in one comparison.

### A12. The current month is partial
Every monthly series ends with a part-month that reads as a steep drop. v3 marks it
`partial: true`. Always anchor windows on the last **complete** month and drop partial points.
On some Site Explorer history endpoints the end bucket is also truncated unless `date_to` is
the last day of a month.

### A13. Search-demand trends can be fake
Estimated traffic and search demand jump when a big keyword's own volume balloons (industry-wide).
When comparing growth across sites, prefer average-volume metrics or check the keyword's
volume history first.

### A14. Rate limits and "approval" errors
v3: 60 requests/minute; 429 on overload or dynamic throttling. The client backs off. Fan-out is
capped at 3-10 threads per job. Run **one job at a time** (see C1) or you will multiply that.

### A15. Know which calls cost what
- v3 paid endpoints: min **50 units** per request; cost scales with rows x fields. Ask only for
  the fields you use (`select`).
- **Management endpoints are free** (create projects, Brand Radar reports/prompts).
- Brand Radar requests returning **only custom-prompt data are free**.
- **Custom prompt checks** are a separate monthly allowance (5,000 on the original account):
  each prompt x platform x run uses one. 5 prompts x 2 platforms daily = 10/day per report. The
  daily tick script turns polling OFF as soon as each platform has answers. Without it, 50
  reports burn ~15,000 checks a month.
- Site Audit crawls use crawl credits. A 450k-page site crawled for 24 h and used up all
  credits; set `max_pages` (the original runs used 50,000) and stop huge crawls early.

### A16. Creating Site Audit projects
Projects (which are Site Audit projects) are created with `POST /v3/management/projects` (free;
body `project_name`, `mode`, `url`, `protocol`). The connector layer had no create action, which
cost a round of investigation. Starting a crawl needs the Site Audit crawl endpoint/UI.
P5 waits up to ~5 hours for a crawl, then shows "not available".

### A17. Probing write permissions without writing
To check a write scope, call it with a nonexistent target: "does not contain scopes" means
missing; "not found" means the scope is present. Never test with a real write.

---

## B. Scoring method: mistakes in the maths

### B1. Relative scoring rewards tiny samples
A brand with ONE recommending answer scored 79 on P2, because P2 is scaled to the set leader.
**Rule (Guard A):** P1 and P2 are multiplied by `min(1, subject_answers / 15)` for every brand,
and P2 uses shrinkage toward the set average plus the same damping.

### B2. Absolute ceilings must be per source
A single 100k ceiling for P7 over-penalised YouTube (few videos even for big brands) and capped
big web counts. Ceilings are per source: web 1,000,000; Reddit 100,000; YouTube 1,000.

### B3. Two sources measuring the same thing
Brand Radar web mentions and Content Explorer page counts nearly matched (5,595 vs 5,625;
10,568 vs 11,284). Counting both double-weighted web mentions. Content Explorer was dropped.
**Rule:** before adding a source to a pillar, check it isn't a near-duplicate of one you have.

### B4. "Discouraged" was over-applied
The first answer-reading prompt labelled "free plan has limits" as discouraged. Now a second
check runs on every "discouraged" reading: it only stands if the answer steers the reader away
(not for X, worse than Y, advised against). Plan limits are not discouragement.

### B5. "Popular" counts as recommended
Owner decision: "X is a popular tool" / widely used / trusted by many = Recommended. The reading
prompt says so explicitly, and the report tooltips explain the three labels.

### B6. LLM tagging was non-deterministic
Re-scoring the same set gave different P3 values: tags weren't cached, and batch order varied.
**Rule:** temperature 0, fixed tag lists, and cache each tag by value (`ass_tag_cache`).
Three identical runs must give identical scores; test that after any P3 change.

### B7. Answers about a brand vs answers that merely name it
P2/P3 only use **subject** answers (the brand is described, compared, listed or recommended),
not answers where the name is a cited data source or an incidental mention. Without this,
one brand's 52 AI Overview answers dropped to 29 real ones, and to 0 on ChatGPT.

### B8. A comparison is only a finding if both sides measure the same thing
Recurring error across projects: comparing a volume before vs after when the keyword set
underneath changed, or comparing a real result against an empty one ("lost every position").
Check both sides use the same scope, country, index and window.

---

### B9. "Mixed" answers: a recommendation with a caveat is not a clean recommendation
Reading "Recommended" labels showed many answers that recommend a brand and in the same breath name a drawback
(price, plan limits). Counting them as full recommendations flattered the leader and hid the complaint. P2 now has
Mixed (50): recommended + any real negative point in the stored "worst things" reading, decided in code
(`p2_label`), so a re-label needs no new LLM calls. "Discouraged" became Negative everywhere (chart, counts,
quotes, tooltips, CSV).

### B10. A pillar can be absent because the data was cut off, not because the brand is bad
A Site Audit crawl that stopped at its credit limit had no P5. Score from what was collected, say "partial crawl"
on the page, and never put a zero in for it.

## C. Code structure and operations

### C1. Batch runners collided
Two shell batch runners overwrote each other's list and log; one died silently after one
submission; a `pgrep` wait loop matched itself. Concurrent scoring runs also raced on a lazy
module import ("Table already defined") and produced broken snapshots.
**Rule:** one scoring job at a time per machine. If you add batch scoring, use a queue table
with a row lock (`SELECT ... FOR UPDATE SKIP LOCKED`) and one worker, and show queued / running /
failed in the Scores page. Don't loop `pgrep`.

### C2. Running a module as `__main__` loads it twice
`python -m applications._ai_search_score_scoring` loaded the file as `__main__`; a later lazy
import loaded it again as `applications._ai_search_score_scoring`, re-declaring every table on
the shared SQLAlchemy `Base` -> `InvalidRequestError: Table 'ass_snapshots' is already defined`.
**Rule:** entry points live in `applications/cli.py`. Modules with models are never run directly.

### C3. One Ahrefs client
Custom prompts and country detection originally posted straight to the connector proxy, with
their own error handling and no retries; scoring used the shared client. Two behaviours for the
same failure. **Rule:** all Ahrefs traffic goes through `src/connectors.invoke()`.

### C4. Swallowed exceptions hid failures
23 `except Exception` blocks; a failed LLM read returned `{"_error": ...}` and was counted as
"no data". In review, "no data" and "a call failed" looked identical. **Rule:** when you catch,
record the failure on the run (`run.notes`) so the report and reviewer can see it.

### C5. Shared counters across threads
The LLM cost counter is updated from 4-10 threads without a lock, so the $3/report budget guard
can undercount slightly. Add a `threading.Lock` if you rely on the guard being exact.

### C6. Report pages were slow and heavy
Every report page rebuilt every raw-data table and re-cleaned ~3,900 answers with 12 regexes
(~0.85 s of a 1 s request) and shipped up to 1 MB of HTML. **Fix if you scale:** clean answer text
once at storage time or cache built tables per snapshot (`ass_report_cache` exists); build only
the tables a page needs; send 10 rows and load the rest on demand.

### C7. The database grows ~6 MB per report
Every re-score stores a full copy of up to 2,000 answer texts. `ass_answers.resp_hash` (sha256 of
the text) lets old runs' text be deleted while re-scores still reuse earlier readings. Keep the
latest 2 finished snapshots per submission in full, and never prune `source='custom'` answers
(later runs reuse them when Brand Radar stops returning them). See docs/DATA.md.

### C8. Never aggregate huge JSON columns in one query
`array_agg(response::text)` over `ass_api_calls` (170 MB of JSON) made the shared Postgres run out of
memory and restart, taking every app on the server down with it. Use `LIMIT`, `left()` on
one row at a time, or `pg_column_size()` for sizes. Don't run exploratory queries on production.

### C9. Tooltips drift from formulas
Every pillar section has a "How this is calculated" tooltip (`_ai_search_score_tooltips.py`).
**Rule:** any change to a formula, threshold or module updates the matching tooltip in the same
change. They were written so that someone could reverse-engineer the score from them alone.

### C10. Writes on GET, empty-list "all"
In a sibling project, a bulk endpoint treated `ids: []` as "all rows" and re-approved everything
during a smoke test. **Rule:** empty selection = nothing; mutations are POST only.

### C11. LLM JSON quirks
Some models wrap a JSON object in a one-element array under `response_format=json_object`. The
parser takes the first dict in a list. Some Google models intermittently 400 with "User location
is not supported"; `llm_json` retries on a fallback model.

---

## D. Process

### D1. Check every credential before saying something doesn't exist
The original builder had two Ahrefs accounts/workspaces with different projects. Reports and
projects created in one are invisible to the other ("Report not found"). Every Brand Radar report
a combined analysis reads must be visible to the same key.

### D2. Decisions belong in writing next to the code
Weights, thresholds and labels were decided over ~25 review rounds. They're recorded in
docs/DECISIONS.md; constants that came from a decision are commented "DECIDED". When you change
one, say why there.

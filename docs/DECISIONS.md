# Product decisions

These were agreed with the project owner over ~25 review rounds (10–15 Dec 2026). They're the reasons behind
the constants in the code. If you change one, add a dated line here saying what and why.

## Product
- **What it is:** a brand submits its website and 3–5 competitors; the app grades the brand 0–100 on how
  visible and how well described it is in AI search, compared with those competitors, across 7 pillars.
- **Flow:** submission (form, CSV import or manual) → **manual cleanup** by a reviewer → Site Audit project for the
  brand site → scoring (background job) → enrichment (report extras) → reviewer checks the report → publish to
  the password portal.
- **Two AI platforms only:** ChatGPT and Google AI Overviews (both the tracker index and the older keyword index).
  Gemini, Perplexity, Copilot and AI Mode are out of scope.
- **Relative scoring is accepted:** every report says "compared with the competitors you named". A brand that names
  weak rivals looks strong.

## Score
- **Weights:** P1 Share of voice 25 · P2 Recommended 20 · P3 Consistency 15 · P4 Branded search 10 ·
  P5 Technical 10 · P6 AI + direct visits 10 · P7 Web mentions 10. (A later calibration proposed P1 30 / P3 10;
  it was never approved. Stay on 25/15.)
- **Grades:** Leader 80+ · Strong 65+ · Average 45+ · Weak 25+ · Invisible below 25 (on the rounded score).
- **Not available ≠ 0.** Missing data shows "not available"; the pillar is dropped for the whole set and weights
  re-normalise. A brand with 0 answers while competitors have data is a real 0.
- **No reviewer force-include.** A report under the minimum is flagged and the batch moves on.
- **Absolute log scales** (fixed ceilings) for P4 (1M searches), P6 (10M visits), P7 (web 1M, Reddit 100k, YouTube
  1k), so the same number means the same score in every report.
- **P2 labels (17 Dec):** Recommended 100 / **Mixed 50** / Mentioned 30 / **Negative 0** ("Discouraged" was renamed
  Negative). "Popular / widely used / trusted" counts as Recommended. The rule is deterministic from the stored
  reading: an answer that would be Recommended but names any negative point (the "worst things" reading is not
  "not stated"; pricing and plan limits count) is **Mixed**; a Mentioned/Listed answer with a negative point, or an
  explicit steer-away, is **Negative**. Brand Radar sentiment is shown as context, not blended into P2.
- **P2 and P7 charts show raw counts** (stacked bars on one shared scale, no percentages). A "Mentions drawbacks"
  layer lists the negative points per brand and platform with example quotes. Scores are unchanged by the charts.
- **P4 uses the current monthly volume** of the brand-name keywords (Brand Radar search demand results), fixed log
  scale 1M = 100, 20% trend. It was the 3-month timeline average.
- **P5 from a partial crawl:** if a Site Audit crawl stopped early, P5 is scored from what was collected and the P5
  page carries a "partial crawl" caveat (missing is not zero).
- **P7 domain fallback:** when a name only matches unrelated items (every source ≥10 judged items under 10%
  precision), the sample and count switch to the domain string, judged the same way, and the report says so.
- **P2 and P1 small-sample damping:** × min(1, subject answers ÷ 15).
- **P3:** six key questions (what it does, products, best things, worst things, who it's for, pricing); per
  platform; plain average of question agreement; custom-prompt answers are NOT scored (shown in drift only).
  One platform only? Score consistency on that platform.
- **P3 drift** (shown, not scored): latest vs ~6 months earlier, questions Q1, Q2, Q6.
- **P5:** Site Audit of the brand site only; (Health + AI Discoverability) ÷ 2, or Health alone. Wait up to
  5 hours for a crawl, then "not available". A crawl of the same domain under 30 days old may be reused.
- **P6:** AI-assistant + direct visits (12 months, all countries), AI share of visits, growth (last 3 full months
  vs the same 3 months 6 months earlier), weights 50 / 30 / 20. Both AI and direct = 0 → score 0.
- **P7:** Brand Radar web mentions only for the web source (Content Explorer was dropped: it double-counted),
  plus Reddit and YouTube; sources weighted 50 / 25 / 25 (inferred by the builder when Content Explorer was
  dropped; never explicitly confirmed by the owner).
- **Ambiguous names:** P1 and P7 counts are scaled automatically by estimated name precision and flagged.

## Data and cost
- **Pool:** 200 answers per site × platform, picked by search volume. Indefinite retention approved.
- **LLM budget:** $3 per report hard stop. Real spend: ~$0.15–0.35 for scoring, ~$0.10–0.20 for enrichment.
- **Reuse:** identical Ahrefs calls (same arguments, same day) are reused across reports.
- **Retries:** 3 per call; stop immediately on auth / quota / invalid-argument errors.
- **Country:** the brand site's top organic-traffic country. A brand with no traffic uses the most common top
  country among its competitors. Global brands whose traffic leader isn't a market statement → Worldwide.
- **Thin brands:** if a brand has too few AI answers, run **custom prompts** (5 prompts about the brand,
  ChatGPT + AI Overviews, daily) and turn polling off as soon as each platform has answers.
- **Display rights:** AI-answer excerpts, cited URLs and Ahrefs numbers may be shown in public reports and exports.

## Cleanup-stage checks (17 Dec)
Four checks run at cleanup and write **suggestions** into the existing accept / dismiss list. They are
informational: they never block "Ready" and never touch scoring. They run automatically for new submissions after
import (`AUTO_CHECKS=0` turns that off), per submission with "Run checks", and in bulk for ticked rows. Existing
submissions are not backfilled (Ahrefs cost). Results are cached per brand for 7 days.
1. **Squashed names** (no Ahrefs): a name with no space that is the domain stem ("Judithstoop") is proposed as the
   properly spaced name, from the site's own title text when it can be fetched, else from the domain words (LLM).
2. **Name precision** (4 Ahrefs calls per brand): AI-answer count (ChatGPT + AI Overviews, report country or
   worldwide), Keywords Explorer volume of the name, ~10 sample answers judged by an LLM ("about the brand at this
   domain?"). Too broad = precision <85% (≥4 judged) or a generic name with ≥1,000 answers: suggests a contextualised
   name + category ("Ra" → "Resident Advisor"). Too narrow = 0 answers while the domain has ≥300 organic visits.
   If the report country has no AI answers, the same count is taken worldwide (+2 calls) so a thin country is not read
   as a bad name.
3. **Competitor strength** (reuses 2): a competitor under 100 visits, 30 name searches and 5 AI answers is near zero;
   if every competitor is, the set is flagged "will likely produce an empty report".
4. **Country fit** (reuses 2 + top traffic country): flags a country report where at least half of the brands (≥2)
   get most of their traffic from another country, and a country with no AI answers at all; the suggestion sets the
   country or Worldwide. A Worldwide report is only flagged when ≥2 brands are ≥70% from one country (low severity).

## Access
- Public reports are behind a **portal**: one password field; the password is the submitted website with dots
  replaced by dashes (`acme.com` → `acme-com`). Rate limit 10 tries a minute per IP. The owner accepted the
  risk that this is guessable. Before a wide launch, add a per-report code or an email check.
- The internal app has no login of its own; run it behind your own auth.

## Explicitly not built
- Issue-review agent + optimisation loop (proposed: log issues, agent proposes fixes, owner approves, replay
  on stored reports, keep or revert).
- Email to submitters.
- Batch queue with a single worker (see LESSONS C1).

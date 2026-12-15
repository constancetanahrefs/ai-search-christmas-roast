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
- **P2 labels:** Recommended 100 / Mentioned 30 / Discouraged 0. "Popular / widely used / trusted" counts as
  Recommended. Discouraged needs the answer to steer the reader away (a second check confirms it). Brand Radar
  sentiment is shown as context, not blended into P2.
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

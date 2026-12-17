"""AI Search Score — "how this is calculated" tooltips for every P1–P7 section.
Written from the scoring code (docs/SCORING.md is the long-form version).
Written 14 Dec: two independent drafts, blind reverse-engineering test, merged (accuracy 8.7/10, clarity 8.2/10).
KEEP IN SYNC: any change to a formula, threshold or module must update the matching entry here in the same change."""
from __future__ import annotations

from markupsafe import escape

TT = {
 "P1.pillar": [
  "Count the latest AI answers (one per question) in the report country that name each site, on ChatGPT and AI Overviews separately.",
  "An answer names a site if it contains one of the site's search names, plus a context word if the name is ambiguous.",
  "Answer sample = the 200 most-searched AI answers per site and platform that name the site; an AI model checks which ones really mean this brand, and that share is the name precision.",
  "If a site has 20+ answers in the sample on a platform, multiply its count there by its name precision.",
  "Use a platform only if the set (your brand and its competitors) has 30+ mentions there; if no platform does, use any platform with more than 0.",
  "Share = the site's mentions ÷ all sites' mentions on that platform; average the shares over the platforms used.",
  "Score = your share ÷ the highest share in the set × 100."
 ],
 "P1.heatmap": [
  "Named = the site's count of latest AI answers naming it in the report country, multiplied by its name precision when it has 20+ answers in the answer sample on that platform.",
  "Answer sample = the 200 most-searched AI answers per site and platform that name the site, one per question; \"Pool answers\" is how many of these name the site.",
  "Each cell = the site's named count ÷ the named counts of all sites in the set on that platform.",
  "About the brand = sample answers that really mean this brand and where an AI model judged it the subject: described, compared, listed or recommended, not just cited as a data source."
 ],
 "P1.gap": [
  "Take your share of mentions on each platform, and the leader's share (the highest share in the set on that platform); both use the scaled mentions from the table.",
  "Gap = your share − the leader's share, in percentage points."
 ],
 "P1.topics": [
  "Answer sample = the 200 most-searched AI answers per site and platform that name the site.",
  "An AI model sorts the questions in the answer sample into 8–12 industry topics, one topic per question.",
  "Per topic, count each site's subject answers (answers that really mean the brand and describe, compare, list or recommend it).",
  "Cell = the site's count ÷ all sites' counts in that topic; the number in brackets is the count.",
  "A topic with fewer than 10 subject answers across the set is thin.",
  "A topic is weak if your share is less than half of the leader's share; thin topics are skipped."
 ],
 "P1.domains": [
  "Take your first 2 weak topics (your share is under half of the topic leader's).",
  "For each, take up to 10 stored questions in that topic with the highest search volume.",
  "Ask Brand Radar which domains the ChatGPT and AI Overviews answers to those questions cite.",
  "Remove the domains of all sites in your set.",
  "Rank the rest by the number of answers citing them and show the top 5, with pages cited and Domain Rating (DR)."
 ],
 "P1.weak": [
  "Answer sample = the 200 most-searched AI answers per site and platform that name the site.",
  "Drop thin topics (fewer than 10 subject answers across the set).",
  "List each remaining topic where your share of subject answers is less than half of the topic leader's share.",
  "For each, show your share, the leader's share and the number of subject answers in the topic."
 ],
 "P2.pillar": [
  "Answer sample = the 200 most-searched AI answers per site and platform that name the site.",
  "Take each site's subject answers from it: answers that really mean the brand and describe, compare, list or recommend it.",
  "An AI model labels each answer Recommended or Mentioned (or a steer-away) and lists the negative points it names. Any negative point (about the brand or its products, pricing and plan limits included) turns Recommended into Mixed and Mentioned into Negative. Points: Recommended 100, Mixed 50, Mentioned 30, Negative 0.",
  "Set average = the average points of all labelled subject answers in the set.",
  "Raw = (the site's sum of points + 3 × set average) ÷ (the site's answers + 3).",
  "If the site has fewer than 15 answers, multiply raw by answers ÷ 15.",
  "Score = your raw ÷ the highest raw in the set × 100."
 ],
 "P2.per_site": [
  "Answer sample = the 200 most-searched AI answers per site and platform that name the site; use each site's subject answers from it.",
  "An AI model labels each one. Recommended: named best or first choice, in a recommended shortlist with positive framing, or called popular, widely used, well established or trusted.",
  "Mentioned: named neutrally among options, in passing, or as an example or comparison.",
  "Mixed: the answer would be Recommended but also names a negative point about the brand or its products (pricing and plan limits count, e.g. a limited trial or expensive at scale).",
  "Negative: the answer only mentions the brand and names a negative point, or steers the reader away (warned against, worse than alternatives, not for this use).",
  "Mentioned and Recommended carry no negative point.",
  "Bars = the number of answers with each label, per site."
 ],
 "P2.by_platform": [
  "Answer sample = the 200 most-searched AI answers per site and platform that name the site.",
  "Take your brand's labelled subject answers from it, using the same labels as Positioning per site.",
  "Count Recommended, Mixed, Mentioned and Negative answers separately for ChatGPT and AI Overviews."
 ],
 "P2.counts": [
  "These are the exact counts behind the bars: Recommended, Mixed, Mentioned and Negative subject answers per brand.",
  "Answers = Recommended + Mixed + Mentioned + Negative for that brand.",
  "Click a number to read those answers."
 ],
 "P2.quotes": [
  "For each labelled answer, an AI model picks one quote of up to 25 words (Mixed and Negative answers also show the negative point they name).",
  "Quotes with similar meaning (similarity of 0.80 or more) are grouped.",
  "Each group shows its most typical quote and the number of answers in the group.",
  "Groups are ranked by that number."
 ],
 "P2.sentiment": [
  "Take all latest AI answers (one per question) in the report country that name each brand, on ChatGPT and AI Overviews added together.",
  "Use Ahrefs' own sentiment tag for each answer.",
  "Positive, neutral or negative % = answers with that tag ÷ answers naming the brand.",
  "One answer can be both positive and negative, so the total can pass 100%.",
  "This is not used in the score."
 ],
 "P2.rec_share": [
  "For each site, share = Recommended subject answers ÷ all labelled subject answers.",
  "Leader = the site with the highest share.",
  "Gap = your share − the leader's share, in percentage points."
 ],
 "P2.weights": [
  "Each labelled subject answer earns points: Recommended 100, Mixed 50, Mentioned 30, Negative 0.",
  "These points feed the P2 score."
 ],
 "P2.recfor": [
  "Take up to 40 Recommended answers per brand.",
  "An AI model writes in 2–5 words what each answer recommends the brand for.",
  "Phrases with similar meaning are grouped.",
  "Show the 3 biggest groups; the number = answers that say it."
 ],
 "P2.pages": [
  "Answer sample = the 200 most-searched AI answers per site and platform that name the site.",
  "Take the stored answers in it for your competitors that do not contain your name.",
  "Collect the source pages those answers cite, removing pages from any domain in your set.",
  "Count the answers citing each page and show the top 10.",
  "Type = Ahrefs page type; Topic = 1–3 words written by an AI model."
 ],
 "P3.pillar": [
  "Answer sample = the 200 most-searched AI answers per site and platform that name the site; subject answers are those where the brand is the subject.",
  "For each platform with 15+ subject answers, take up to 50 with the highest search volume.",
  "An AI model pulls out what each answer says on 6 questions: what it does, products, best things, worst things, who it is for, pricing (\"not stated\" is skipped), then groups the answers to each question by meaning.",
  "One-answer questions (what it does, who it is for, pricing): agreement = answers in the biggest group ÷ answers stating it.",
  "List questions (products, best, worst): an item is consensus if 20%+ of answers name it; each answer scores the share of its items that are consensus; agreement = the average.",
  "Count a question on a platform only if 10+ answers state it, and a site needs 2+ counted questions.",
  "Raw = the plain average of the counted agreements; score = your raw ÷ the highest raw in the set × 100.",
  "A brand with 0 subject answers scores 0; if it has some but too few for the rules above, P3 is dropped for the whole set."
 ],
 "P3.drift": [
  "Take up to 50 top-search-volume subject answers about your brand from 183 days ago, and today's top 50 (needs 15 old answers).",
  "Keep only questions asked in both periods (similar meaning, similarity 0.80 or more); needs 10 such pairs.",
  "For what it does (Q1), products (Q2) and pricing (Q6), find the most common answer in each period (needs 10 stating answers in each period).",
  "If the most common answers differ, an AI model judges whether the meaning changed; different wording with the same meaning is not drift."
 ],
 "P3.key_questions": [
  "Consensus now = the biggest meaning group for this question on this platform.",
  "Agreement for one-answer questions (what it does, who it is for, pricing) = answers in the biggest group ÷ answers stating it.",
  "Agreement for list questions (products, best, worst): an item counts if 20%+ of answers name it; each answer scores the share of its items that count; agreement = the average.",
  "Answers stating / read = answers that state a value ÷ subject answers read (up to 50).",
  "The 6-months-ago value and Drifted? come from the drift check, which covers only what it does, products and pricing."
 ],
 "P3.avg": [
  "For each site, the plain average of its agreement % over all question-platform pairs with 10+ stating answers.",
  "A site needs at least 2 such pairs to get a value.",
  "This raw % is the number the P3 score is based on."
 ],
 "P3.coverage": [
  "Coverage = answers that state a value for this question ÷ subject answers read (up to 50 per qualifying platform).",
  "Agreement is worked out as in the Key questions table."
 ],
 "P3.summary": [
  "Average agreement = your raw average agreement % over the counted question-platform pairs.",
  "Facts drifted = how many of the tracked facts (what it does, products, pricing, across platforms) the 6-month check judged as changed in meaning.",
  "Lowest agreement = the counted question with your lowest agreement %."
 ],
 "P4.pillar": [
  "Take the CURRENT monthly search volume of the brand-name keywords in Brand Radar (search demand results, exact brand name only) in the report country (Worldwide = global volume). This is the same sum as the keyword-level export.",
  "Volume = current monthly search volume (Ahrefs' current rounded figure; before 16 Dec the report used the 3-month average from the timeline).",
  "Level points = 100 × log10(1 + volume) ÷ log10(1 + 1,000,000), capped at 100 (1,000 → 50, 10,000 → 67).",
  "Trend (still from the monthly timeline) = (last 3 complete months − the same 3 months a year earlier) ÷ the year-earlier figure, capped at −50% to +50%.",
  "Trend points = 50 + 100 × trend (−50% = 0, no change = 50, +50% = 100).",
  "Score = 80% level points + 20% trend points (level points only if there is no year-ago data).",
  "If the biggest brand in the set has under 100 searches a month, P4 is left out for everyone."
 ],
 "P4.trend": [
  "Take each brand's monthly branded searches for the last 12 complete months.",
  "Each month's value = that month ÷ the brand's own 12-month average × 100, so brands of different size fit on one chart; 100 = its normal month."
 ],
 "P4.key": [
  "Searches / mo = your current monthly branded search volume (brand-name keywords, Ahrefs current figure).",
  "Trend = that average ÷ the average of the same 3 months a year earlier − 1.",
  "Share = your current volume ÷ the sum of all brands' current volumes in the set."
 ],
 "P4.growth": [
  "For every brand in the set, show the same three numbers as Key numbers: current searches / mo, change vs the same 3 months a year earlier, and share of the set's total."
 ],
 "P4.keywords": [
  "Take Brand Radar's search demand keyword list for your brand name(s).",
  "Keep branded keywords only (keywords containing your brand name).",
  "Show the top 5 by monthly searches in the report country (global searches for Worldwide).",
  "KD = Ahrefs Keyword Difficulty."
 ],
 "P5.pillar": [
  "Use the latest finished Ahrefs Site Audit crawl of your brand's site; competitors are not scored.",
  "Score = (Health score + AI Discoverability score) ÷ 2.",
  "If there is no AI Discoverability score, score = Health score.",
  "It is a fixed 0–100 scale, not compared with competitors."
 ],
 "P5.health": [
  "Health score from the latest finished Ahrefs Site Audit crawl: the share of crawled URLs on your site without errors, 0–100."
 ],
 "P5.ai": [
  "AI Discoverability score taken directly from the latest finished Ahrefs Site Audit crawl, 0–100."
 ],
 "P5.crawl": [
  "All numbers come from the latest finished Ahrefs Site Audit crawl of your site.",
  "Shown: crawl date, status, pages crawled, critical issues, warnings and broken pages.",
  "Combined score = (Health score + AI Discoverability score) ÷ 2."
 ],
 "P5.issues": [
  "Take the issues of type AI Discoverability from the latest Site Audit crawl.",
  "Sort Critical first, then by number of pages affected, and take the top 5.",
  "How to fix = Ahrefs' fix advice, shortened by an AI model.",
  "Show up to 3 example pages per issue."
 ],
 "P6.pillar": [
  "Use Ahrefs Site Explorer traffic estimates, all countries, for the last 12 complete months; if AI-assistant plus direct visits are 0, the score is 0.",
  "Monthly AI + direct = (AI-assistant visits + direct visits) ÷ months; volume points = 100 × log10(1 + monthly AI + direct) ÷ log10(1 + 10,000,000), capped at 100.",
  "AI share = AI-assistant visits ÷ all visits; share points = your AI share ÷ the highest AI share in the set × 100.",
  "Growth = change in AI + direct visits, last 3 full months vs the same 3 months 6 months earlier, capped at −100% to +100%; growth points = 50 + 50 × growth.",
  "Score = 50% volume points + 30% share points + 20% growth points (60% volume + 40% share if there is no growth data)."
 ],
 "P6.now_vs": [
  "AI + direct visits in the last 3 full months, and in the same 3 months 6 months earlier (all countries).",
  "Change % = last 3 months ÷ earlier 3 months − 1.",
  "Of which AI = the AI-assistant visits within each period's total."
 ],
 "P6.key": [
  "AI + direct visits / mo = your AI-assistant + direct visits over the last 12 complete months ÷ 12 (all countries).",
  "AI share = your AI-assistant visits ÷ all your visits over the same 12 months.",
  "Leader's AI share = the highest AI share among the sites in the set."
 ],
 "P6.mix": [
  "For each site, take all visits over the last 12 months (all countries).",
  "Direct, AI assistants and all other channels are each shown as a % of those visits."
 ],
 "P6.referrers": [
  "For each site, split its AI-assistant visits by the AI tool they came from (ChatGPT, Perplexity, …).",
  "Show the site's 4 biggest tools and group the rest as Other.",
  "Each % = visits from the tool ÷ the site's total AI-assistant visits."
 ],
 "P6.share_series": [
  "For each of the last 12 complete months, AI share = AI-assistant visits ÷ all visits, per site.",
  "Each month's value = that share ÷ the site's own 12-month average share × 100, so sites fit on one chart; 100 = its normal month."
 ],
 "P6.per_site": [
  "Channel table: visits per channel over the last 12 months, each channel's share of all visits, and the previous 12 months.",
  "Top pages: the 10 landing pages with the most AI-assistant visits over the last 12 months."
 ],
 "P7.pillar": [
  "In Brand Radar, count pages containing the brand name (name match, not domain): web pages (worldwide), Reddit threads (report country), YouTube videos.",
  "Sample up to 100 items per source for each site; an AI model judges each 'really this brand?' (yes/no). Multiply the count by the share judged yes (sample precision). No sample = not adjusted.",
  "Drop a source if no site in the set has 20+.",
  "Points per kept source = 100 × log10(1 + count) ÷ log10(1 + ceiling), capped at 100; ceilings: web 1,000,000, Reddit 100,000, YouTube 1,000.",
  "Score = weighted average of points: web 50%, Reddit 25%, YouTube 25%, re-scaled to 100% over the kept sources; fixed scale, not compared with competitors."
 ],
 "P7.split": [
  "For each site, take the adjusted counts of web pages, Reddit threads and YouTube videos naming it.",
  "Each source's share = its count ÷ the sum of the three."
 ],
 "P7.counts": [
  "Raw counts of web pages (worldwide), Reddit threads (report country) and YouTube videos that contain each site's name, then the adjusted count (raw × share of the sampled items judged really this brand) that is scored.",
  "Counted in score = sources where at least one site in the set has 20+."
 ],
 "P7.not_you": [
  "Sample pages that name a competitor but contain neither your name nor your domain: up to 100 web pages (most relevant first), up to 100 Reddit threads, and up to 50 YouTube videos (most views first).",
  "Group web pages by domain, Reddit threads by subreddit, and YouTube videos by channel.",
  "Show the domains, subreddits and channels with the most sampled items; counts are of these samples, not all pages."
 ],
 "P7.types": [
  "Take the same sampled web pages as in Mentioned, but not you (up to 100).",
  "An AI model sorts each page by its title and URL into: Article, Landing page, Listing, Tool, Site page, Document, Video, User content or Other.",
  "Count = pages per type; share = that count ÷ all sampled pages."
 ]
}

# module title prefix -> key (titles are matched with startswith, longest first)
TITLE_KEY = {
    "Share of voice: brand × platform": "P1.heatmap", "Gap to the leader": "P1.gap",
    "Share of voice by topic": "P1.topics", "Where to get mentioned": "P1.domains", "Weak spots": "P1.weak",
    "Positioning per site": "P2.per_site", "Positioning by platform": "P2.by_platform", "Answer counts behind the bars": "P2.counts",
    "Quotes": "P2.quotes", "What AI says about you": "P2.quotes", "Sentiment share": "P2.sentiment",
    "Recommended-answer share": "P2.rec_share", "Score weights": "P2.weights", "Recommended for what": "P2.recfor",
    "Pages where competitors are cited": "P2.pages",
    "What changed in 6 months": "P3.drift", "Key questions": "P3.key_questions", "Average agreement by brand": "P3.avg",
    "Coverage per question": "P3.coverage", "Summary": "P3.summary",
    "12-month trend": "P4.trend", "Growth and share by brand": "P4.growth", "Top 5 branded keywords": "P4.keywords",
    "Health and AI Discoverability": "P5.pillar", "Health score": "P5.health", "AI Discoverability": "P5.ai", "Crawl": "P5.crawl",
    "Top 5 issues": "P5.issues",
    "Last 3 full months": "P6.now_vs", "AI visits: now vs": "P6.now_vs", "Traffic mix": "P6.mix", "Top AI referrer": "P6.referrers",
    "AI share of total traffic": "P6.share_series", "Per-site detail": "P6.per_site",
    "Web / Reddit / YouTube split": "P7.split", "Mentions: you vs competitors": "P7.counts", "Mentioned, but not you": "P7.not_you",
    "By content type": "P7.types",
}
_ORDER = sorted(TITLE_KEY, key=len, reverse=True)
# "Key numbers" exists on P4 and P6: resolved by the source tag
SRC_KEY = {("Key numbers", "Brand Radar: Search demand"): "P4.key", ("Key numbers", "Traffic Explorer"): "P6.key"}


def key_for(title: str, src: str = "") -> str | None:
    t = str(title)
    if (t, src) in SRC_KEY:
        return SRC_KEY[(t, src)]
    return next((TITLE_KEY[p] for p in _ORDER if t.startswith(p)), None)


def tip(key: str | None, label: str = "How this is calculated") -> str:
    steps = TT.get(key or "")
    if not steps:
        return ""
    li = "".join(f"<li>{escape(s)}</li>" for s in steps)
    return (f'<span class="r-i" tabindex="0" role="button" aria-label="{label}">ⓘ'
            f'<span class="r-tt" role="tooltip"><b>{label}</b><ol>{li}</ol></span></span>')

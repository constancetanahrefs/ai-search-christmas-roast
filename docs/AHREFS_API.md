# Calling the Ahrefs API

The app reads Ahrefs data in one place, `src/connectors.invoke(cap_id, args)`. You choose the backend with
`AHREFS_BACKEND`:

| Backend | When | Auth |
|---|---|---|
| `api_v3` (default) | Anywhere. Public REST API, `https://api.ahrefs.com/v3` | `AHREFS_API_KEY` (Bearer). Created by a workspace owner/admin in Ahrefs: Account settings → API keys |
| `connector` | You run a proxy that already understands the capability ids (the original Letaido host) | the proxy injects it; `AHREFS_SECRET` is the credential name to pass |

The rest of this page is about `api_v3`. It was checked against the official OpenAPI spec
(`https://docs.ahrefs.com/openapi.json`, 161 paths) and live calls on 15 Dec 2026.

## Basics

```bash
curl -s https://api.ahrefs.com/v3/subscription-info/limits-and-usage \
  -H "Authorization: Bearer $AHREFS_API_KEY"
```

- **Units.** Most endpoints spend API units: at least 50 per request, more with rows x fields. Always send
  `select` with only the fields you need. Check the balance with `/subscription-info/limits-and-usage`.
- **Free:** `/management/*` (projects, Brand Radar reports and prompts), and Brand Radar requests that return
  only custom-prompt data (`prompts=custom` with your `report_id`).
- **Free test targets:** Site Explorer calls on `ahrefs.com`, `yep.com`, `firehose.com`; Keywords Explorer with
  only the keywords `ahrefs`, `yep`, `firehose`. Use these while developing.
- **Rate limit:** 60 requests/minute by default; HTTP 429 when exceeded or under load. `src/ahrefs_v3.py` retries
  429/5xx with exponential backoff (4 tries).
- **Errors are helpful:** a bad field returns HTTP 400 with the valid list, e.g.
  `bad 'select': no such field 'updated_at'. Available fields: question, response, ..., last_updated`.
  Read the message instead of guessing.
- **GET vs POST.** GET endpoints take `select`, `brand`, `data_source`, `country` as comma-separated strings and
  `where` as a JSON *string*. POST endpoints take JSON arrays/objects.

## Filter syntax (`where`)

```json
{"and": [
  {"field": "response", "is": ["iphrase_match", "acme"]},
  {"or": [{"field": "question", "is": ["iphrase_match", "crm"]}, {"field": "question", "is": ["iphrase_match", "sales"]}]},
  {"not": {"field": "response", "is": ["iphrase_match", "status quo"]}}
]}
```
Fields on `/brand-radar/ai-responses`: `question, response, topic, search_queries, cited_domain,
cited_domain_subdomains, cited_url_exact, cited_url_prefix, response_entity*, inline_*`.
`substring`/`isubstring` no longer work on `topic` and `search_queries`: use `phrase_match`/`iphrase_match`.

## Capability → v3 endpoint map

Every capability the app uses, what it's for, and its v3 translation in `src/ahrefs_v3.py`.

| Capability (in app code) | Used for | v3 endpoint | Status on v3 |
|---|---|---|---|
| `ahrefs_brand_radar.ai_responses_results` (limit 0) | P1 mention counts | `POST /brand-radar/mentions-overview` → `metrics[].total` | ✅ |
| `ahrefs_brand_radar.ai_responses_results` | P2/P3 answer pools, drift, custom-prompt answers | `POST /brand-radar/ai-responses` | ✅ max 1,000 rows, no offset |
| `ahrefs_brand_radar.cited_domains` | P1 weak-topic cited domains | `GET /brand-radar/cited-domains` | ✅ names only (no URL groups on GET), no DR |
| `ahrefs_brand_radar.cited_pages` | P2 cited-page types | `GET /brand-radar/cited-pages` | ❌ no `page_types`; module shows n/a |
| `ahrefs_brand_radar.brand_sentiment_by_brand` | P2 sentiment context (not scored) | – | ❌ (per-answer `brand_sentiment` exists on ai-responses; aggregate it yourself if needed) |
| `ahrefs_brand_radar.web_pages_results` | P7 web-mention count + samples | `POST /brand-radar/web-pages` (pages, **no total**) | ❌ for counts → **P7 not available on v3** |
| `ahrefs_brand_radar.reddit_results` | P7 Reddit | – | ❌ |
| `ahrefs_brand_radar.youtube_videos_results` | P7 YouTube | – | ❌ |
| `ahrefs_brand_radar.search_demand_volume_timelines_by_country` | P4 branded demand | `GET /keywords-explorer/volume-history` per search name | ⚠️ exact-keyword volume, not Brand Radar's brand-query demand |
| `ahrefs_brand_radar.search_demand_results` | P4 keyword table | `GET /keywords-explorer/matching-terms` | ⚠️ no "branded" flag |
| `ahrefs_brand_radar.create_report` | custom prompts | `POST /management/brand-radar-reports` | ✅ free |
| `ahrefs_brand_radar.add_custom_queries` | custom prompts | `POST /management/brand-radar-prompts?report_id=` | ✅ free |
| `ahrefs_brand_radar.update_report` | turn polling on/off | `PATCH /management/brand-radar-reports` (`prompts_frequency`) | ✅ free |
| `ahrefs_brand_radar.get_report_full` | read before update | `GET /management/brand-radar-reports` (filter by id) | ✅ free |
| `ahrefs_brand_radar.get_custom_queries_limits_info` | prompt-check guard | – | ⚠️ uses `CUSTOM_PROMPT_BUDGET` env instead |
| `ahrefs_site_audit.health_score` | P5 | `GET /site-audit/projects?project_id=` | ⚠️ Health score only; no AI Discoverability score |
| `ahrefs_site_audit.get_project_issues` | P5 issues table | `GET /site-audit/issues?project_id=` | ✅ (`importance` Error/Warning/Notice; no description text) |
| `ahrefs_site_audit.export_many` | P5 affected URLs | `GET /site-audit/page-explorer?issue_id=` | ✅ |
| `ahrefs_site_explorer.traffic_breakdown` | P6 channels; AI referrers; landing pages | `POST /site-explorer/traffic-channels` / `traffic-sources` / `traffic-landing-pages` | ✅ (comparison = 2nd call). Needs Traffic Analytics for full rows |
| `ahrefs_site_explorer.traffic_summary` | P6 monthly series | `POST /site-explorer/traffic-chart` `granularity=monthly` | ✅ drop `partial` points |
| `ahrefs_site_explorer.metrics_by_country` | country detection | `GET /site-explorer/metrics-by-country` | ✅ |
| `ahrefs_keywords_explorer.keywords_overview` | cleanup name check (branded volume) | `GET /keywords-explorer/overview` (`keyword,volume,global_volume`) | ✅ |
| (not wrapped) Site Audit project creation | P5 setup | `POST /management/projects` (`project_name, mode, url, protocol`) | ✅ free |

**What that means for scores on v3:** P7 is "not available" and the overall score re-weights over the
other pillars (section 2.4 of docs/SCORING.md). P5 = Health score only. P4 uses Keywords Explorer volume.
If you need the full method, use the connector backend, or add v3 endpoints to `src/ahrefs_v3.py`
when Ahrefs ships them. The changelog (`https://docs.ahrefs.com/en/api/docs/changelog`) adds Brand Radar
endpoints regularly (web-pages arrived Sep 2026).

### Field-name differences you'll hit

| Connector field | v3 field |
|---|---|
| `search_volume` | `volume` |
| `updated_at` | `last_updated` |
| `model` | `data_source` |
| `sitelinks` | `links` |
| `report.brands[{keywords, urls, mode}]` | `brands[{names, url_groups[{target, scope}]}]` |
| `filters.text_filter` rule DSL | `where` expression |
| `update_interval_chatgpt: daily` | `prompts_frequency: [{data_source: chatgpt, frequency: daily}]` |
| `est_visits` | `visits` |
| level `Critical` | importance `Error` |

## Adding a new Ahrefs call

1. Find the endpoint in the OpenAPI spec; note required fields and the response array key.
2. Try it with `curl` on a free test target.
3. Call it from app code via `run.ah(cap, args)` (scoring/enrichment; gives the day cache, 3 retries and
   error logging) or `invoke()` elsewhere. If you use a new capability id, add its translation to `MAP` in
   `src/ahrefs_v3.py`.
4. Save the raw response: `run.ah` already stores it in `ass_api_calls`, keyed by a hash of cap+args and the
   day. Identical calls on the same day are served from there and cost nothing.
5. Update the tooltip for any score the call feeds (`applications/_ai_search_score_tooltips.py`).

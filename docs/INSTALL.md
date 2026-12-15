# Install guide (for a person or an AI agent)

Written so any coding agent can follow it top to bottom without guessing. Commands assume Linux/macOS with a
POSIX shell. Every step ends with a check. Stop and fix a failed check before going on.

## 0. What you're installing

| Part | What | Needs |
|---|---|---|
| Internal app (`app.py`) | Flask app: submission queue, cleanup, scoring, report preview, exports | Python 3.11+, PostgreSQL 14+, Ahrefs API key, LLM API key |
| CLI (`applications/cli.py`) | `score`, `enrich`, `advice` | same |
| Daily tick (`scripts/custom_prompts_tick.py`) | turns custom-prompt polling off when answers arrive | cron |
| Public portal (`public_site/`, optional) | password-protected public reports | a second database, `scripts/publish_static.py` |

No submission data ships with the repo. You start with an empty database.

## 1. System packages

```bash
python3 --version          # need 3.11 or newer
psql --version             # need PostgreSQL 14+ (server reachable)
```
Ubuntu/Debian: `sudo apt install python3 python3-venv postgresql`. macOS: `brew install python postgresql@16`.

## 2. Code and Python environment

```bash
git clone https://github.com/<owner>/ai-search-christmas-roast.git
cd ai-search-christmas-roast
python3 -m venv .venv && . .venv/bin/activate
pip install -r requirements.txt
```
Check: `python -c "import flask, sqlalchemy, psycopg2, openai, pydantic, dotenv; print('ok')"`

## 3. Database

```bash
createdb ai_search_roast
createdb ai_search_roast_public     # only if you will run the public portal
```
Use a dedicated role in production:
```sql
CREATE ROLE roast LOGIN PASSWORD 'change-me';
GRANT ALL ON DATABASE ai_search_roast TO roast;
-- PG15+: also GRANT ALL ON SCHEMA public TO roast; (run inside the database)
```
Tables are created automatically on first start. You don't need any migration step on a fresh install.
(`migrations/` only holds catch-up SQL for databases created by older versions.)

## 4. Configuration

```bash
cp .env.example .env
```
Fill in at least:

| Variable | Value |
|---|---|
| `DATABASE_URL` | `postgresql+psycopg2://roast:change-me@localhost/ai_search_roast` (Unix socket: `postgresql+psycopg2:///ai_search_roast?host=/var/run/postgresql`) |
| `AHREFS_API_KEY` | Ahrefs → Account settings → API keys (owner/admin creates it). Needs a plan with API access; Brand Radar and Traffic Analytics data need those add-ons |
| `LLM_API_KEY` | an OpenRouter key (default `LLM_BASE_URL`), or any OpenAI-compatible gateway's key |
| `LLM_BASE_URL` | default `https://openrouter.ai/api/v1`. For another provider, also change the model ids (`LLM_MODEL`, `LLM_FALLBACK_MODEL`, `BLOG_MODEL`, `EMBED_MODEL`) to ids it knows |

Check the Ahrefs key (free call):
```bash
set -a; . ./.env; set +a
curl -s https://api.ahrefs.com/v3/subscription-info/limits-and-usage -H "Authorization: Bearer $AHREFS_API_KEY"
```
You should see `limits_and_usage`. A 401 means a wrong key; a 403 means the plan has no API access.

Check the LLM key:
```bash
python - <<'EOF'
from dotenv import load_dotenv; load_dotenv()
from src.llm import console_openai_client
import config
r = console_openai_client().chat.completions.create(model=config.LLM_MODEL, messages=[{"role":"user","content":"Say ok as JSON {\"ok\":true}"}], response_format={"type":"json_object"}, max_tokens=20)
print(r.choices[0].message.content)
EOF
```

## 5. First start

```bash
flask --app app run --port 8080
```
Open http://127.0.0.1:8080/ → redirects to `/applications/ai_search_score/` (the queue, empty).
Check: `curl -s http://127.0.0.1:8080/healthz` → `{"ok": true, ...}` and
`psql "$DATABASE_URL_PLAIN" -c '\dt ass_*'` shows 20 tables.

## 6. Smoke test: score one set cheaply

Use a small answer pool so the test costs a few hundred API units and a few cents of LLM:
```bash
echo "ANSWER_POOL=10" >> .env
```
In the app: **New submission** → site `ahrefs.com`, competitors `semrush.com, moz.com` → open it → set search
names (Ahrefs / Semrush / Moz), category "SEO tool", country US → **Save** and **Mark ready**. Then:
```bash
python -m applications.cli score 1          # prints "snapshot N" after ~1-3 min
python -m applications.cli enrich N         # report extras
```
Open `/applications/ai_search_score/report/1`. Expected on the `api_v3` backend: P1, P2, P4, P6 have numbers;
P3 may be "not available" with only 10 answers; P5 needs a Site Audit project id on the submission; P7 is
"not available" (see docs/AHREFS_API.md). Remove `ANSWER_POOL=10` for real runs (default 200).

## 7. Production

```bash
pip install gunicorn
gunicorn -w 1 --threads 8 -k gthread -t 120 -b 127.0.0.1:8080 app:app
```
- **One worker**, on purpose: background jobs run as threads and detached subprocesses of the web process.
- Logs of scoring/enrichment runs: `data/logs/score_<id>.log`, `data/logs/enrich_<id>.log`.
- Run **one scoring job at a time**. The app doesn't queue; two runs at once fight over rate limits.
- Daily tick (only if you use custom prompts):
  ```
  0 9 * * * cd /path/to/repo && .venv/bin/python scripts/custom_prompts_tick.py >> data/logs/tick.log 2>&1
  ```
- Back up the database daily (`pg_dump -Fc ai_search_roast > backup.dump`). Raw API responses live there and cost
  money to fetch again.

### Security
- **The internal app has no login.** It shows raw data and can spend API units and LLM money. Bind to 127.0.0.1
  and put it behind your own auth (reverse proxy with SSO/basic auth, or VPN).
- POST endpoints have no CSRF tokens. Your proxy should reject cross-origin POSTs (check `Origin`).
- Never commit `.env`. Secrets are read from the environment only.

## 8. Public portal (optional)

```bash
cd public_site
pip install -r requirements.txt
PUBLIC_DATABASE_URL=postgresql+psycopg2://roast:change-me@localhost/ai_search_roast_public \
  gunicorn -w 2 -b 127.0.0.1:8090 app:app
```
Publish reports into it (renders pages from the internal app over HTTP, so the internal app must be running):
```bash
python scripts/publish_static.py --ids 1        # or no args for all
python scripts/publish_static.py --list
```
The portal password for a report is its domain with dots replaced by dashes. Serve it over HTTPS (it sets
secure cookies; set `COOKIE_SECURE=0` only for local testing).

## 9. Using the other backend (connector proxy)

If you run behind a Letaido-style connector proxy that understands capability ids, set
`AHREFS_BACKEND=connector`, `CONNECTOR_URL=http://<proxy>/connectors` and `AHREFS_SECRET=<credential name>`.
Then every pillar, including P7, P5 AI Discoverability and Brand Radar search demand, works as originally built.

## Troubleshooting

| Symptom | Cause / fix |
|---|---|
| `Table 'ass_snapshots' is already defined` | You ran a module directly. Use `python -m applications.cli ...` |
| Pillar "not available" with a note `unsupported: ...` | No v3 equivalent for that data (docs/AHREFS_API.md) |
| `args_invalid: ... Available fields: ...` | The v3 API changed a field name. Fix the translation in `src/ahrefs_v3.py` |
| `forbidden (plan/add-on or units)` | Your Ahrefs plan lacks Brand Radar / Traffic Analytics, or units ran out |
| `LLM budget of $3.0 per report reached` | Raise `LLM_BUDGET_USD` or lower `ANSWER_POOL` |
| 429s in the log | Over 60 req/min. Don't run two scoring jobs at once |
| Report pages take ~1 s | Expected; see LESSONS C6 for the fix if you need speed |

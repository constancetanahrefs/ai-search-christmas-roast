"""All tunables and paths in one place. Everything can be overridden from the environment (.env).

Values marked DECIDED were agreed with the project owner during the original build. Changing
them changes the scores; record why in docs/DECISIONS.md if you do.
"""
import os
from pathlib import Path

ROOT = Path(__file__).resolve().parent
DATA_DIR = Path(os.environ.get("DATA_DIR", ROOT / "data"))        # logs, caches; never committed
DATA_DIR.mkdir(parents=True, exist_ok=True)

# Which Ahrefs credential name to pass when AHREFS_BACKEND=connector (ignored for api_v3).
AHREFS_SECRET = os.environ.get("AHREFS_SECRET", "ahrefs_oauth")

# LLM model ids (OpenRouter naming). Change if your gateway uses other ids.
LLM_MODEL = os.environ.get("LLM_MODEL", "openai/gpt-6-luna")                  # answer reading / tagging / judging
LLM_FALLBACK_MODEL = os.environ.get("LLM_FALLBACK_MODEL", "anthropic/claude-haiku-5.5")
BLOG_MODEL = os.environ.get("BLOG_MODEL", "google/gemini-4-carbon")           # "Top priorities" advice picker
EMBED_MODEL = os.environ.get("EMBED_MODEL", "openai/text-embedding-3-small")

LLM_BUDGET_USD = float(os.environ.get("LLM_BUDGET_USD", "3.0"))  # DECIDED: hard stop per report

# Optional country map {domain: iso2} from a pre-flight pass; used only when a submission has no country.
PREFLIGHT_COUNTRY_FILE = os.environ.get("PREFLIGHT_COUNTRY_FILE", str(DATA_DIR / "preflight_country.json"))

# Public report portal (optional). When set, the queue and report pages show a "Public portal" link. Empty = no link.
PORTAL_URL = os.environ.get("PORTAL_URL", "")

# Cleanup-stage checks (mashed names, name precision, competitor strength, country fit) run automatically for new
# submissions after import. Each brand costs about 4 Ahrefs calls (cached 7 days). Set AUTO_CHECKS=0 to run them by hand only.
AUTO_CHECKS = os.environ.get("AUTO_CHECKS", "1") != "0"

"""Flask entry point for the internal app (queue, cleanup, scoring, report preview).

Run for development:   flask --app app run --port 8080
Run in production:     gunicorn -w 1 --threads 8 -k gthread -t 120 -b 127.0.0.1:8080 app:app
  ONE worker on purpose: background jobs (country detection, custom-prompt setup) run in daemon
  threads inside the web process, and scoring/enrichment run as detached subprocesses started by
  the web process. Several workers would each start their own threads. Scale with --threads.

The internal app is mounted at /applications/ai_search_score/ (the prefix the original host used;
templates, the static publisher and saved links assume it). "/" redirects there.

THERE IS NO LOGIN. The internal app shows raw data and can spend Ahrefs units and LLM money.
Bind it to 127.0.0.1 and put it behind your own auth (VPN, SSO proxy, HTTP basic auth at the
reverse proxy). See docs/INSTALL.md, "Security". The public report portal is public_site/.
"""
import os

from dotenv import load_dotenv

load_dotenv()

from flask import Flask, redirect  # noqa: E402

from src.db import init_db_app  # noqa: E402

app = Flask(__name__, template_folder="templates", static_folder="static")
app.config["MAX_CONTENT_LENGTH"] = 20 * 1024 * 1024   # CSV imports

from applications import ai_search_score as ass  # noqa: E402  (importing registers every model on Base)
from applications import _ai_search_score_enrich, _ai_search_score_blog, _ai_search_score_p7sample  # noqa: E402,F401

app.register_blueprint(ass.blueprint, url_prefix="/applications/ai_search_score")
init_db_app(app)   # create_all() for every imported model


@app.route("/")
def root():
    return redirect("/applications/ai_search_score/")


@app.route("/healthz")
def healthz():
    return {"ok": True, "ahrefs_backend": os.environ.get("AHREFS_BACKEND", "api_v3")}

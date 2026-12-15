"""LLM access through any OpenAI-compatible endpoint.

The app was built against an OpenRouter-style gateway, so model ids look like
"openai/gpt-6-luna", "anthropic/claude-haiku-5.5", "google/gemini-4-carbon".
Point LLM_BASE_URL at OpenRouter (https://openrouter.ai/api/v1) to use those ids as they are.
If you use a different provider, change the model ids in config.py (LLM_MODEL,
LLM_FALLBACK_MODEL, BLOG_MODEL, EMBED_MODEL). The code relies on:
  - chat.completions with response_format={"type": "json_object"}
  - usage.cost on the response (OpenRouter returns it; others may not; the scoring code then
    books a flat $0.0002 per call, so the $3/report budget guard still works, just roughly)
  - embeddings for text-embedding-3-small (1536 dims)

`console_openai_client(slug)` keeps its original name so the app modules didn't need edits;
the slug is sent as a header for spend attribution and is harmless elsewhere.
"""
import os
from typing import Optional

from openai import OpenAI

LLM_BASE_URL = os.environ.get("LLM_BASE_URL", "https://openrouter.ai/api/v1")
LLM_API_KEY = os.environ.get("LLM_API_KEY", "")
DEFAULT_EMBED_MODEL = os.environ.get("EMBED_MODEL", "openai/text-embedding-3-small")


def console_openai_client(app_slug: Optional[str] = None) -> OpenAI:
    if not LLM_API_KEY:
        raise RuntimeError("LLM_API_KEY is not set (see .env.example)")
    headers = {"X-Title": "AI Search Christmas Roast"}
    if app_slug:
        headers["X-App-Slug"] = app_slug
    return OpenAI(base_url=LLM_BASE_URL, api_key=LLM_API_KEY, default_headers=headers)


def embed_texts(texts, *, model: str = DEFAULT_EMBED_MODEL) -> list:
    resp = console_openai_client().embeddings.create(model=model, input=texts)
    return [d.embedding for d in resp.data]

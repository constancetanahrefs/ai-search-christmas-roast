"""Smoke tests: no network, no Ahrefs, no LLM. Need DATABASE_URL pointing at a THROWAWAY database.

    DATABASE_URL=postgresql+psycopg2://localhost/ai_search_roast_test pytest -q
"""
import os

import pytest

if "test" not in os.environ.get("DATABASE_URL", ""):
    pytest.skip("set DATABASE_URL to a database whose name contains 'test'", allow_module_level=True)

from app import app  # noqa: E402

BASE = "/applications/ai_search_score"


@pytest.fixture()
def client():
    return app.test_client()


def test_pages_render(client):
    for path in ["/healthz", BASE + "/", BASE + "/scores", BASE + "/import", BASE + "/log"]:
        assert client.get(path).status_code == 200, path


def test_create_and_clean_submission(client):
    r = client.post(BASE + "/api/submissions", json={"brand_name": "Example", "site_url": "https://example.com",
                                                     "competitors_text": "example.org, example.net"})
    assert r.status_code == 201
    sid = r.get_json()["id"]
    r = client.post(f"{BASE}/api/s/{sid}", json={
        "brand_name": "Example", "domain": "example.com", "search_names": ["Example"], "category": "demo", "country": "us",
        "competitors": [{"name": "Example Org", "domain": "example.org", "search_names": ["Example Org"]}],
        "mark_ready": True, "confirm_few": True})
    assert r.status_code == 200 and r.get_json()["portal_password"] == "example-com"
    assert client.get(f"{BASE}/s/{sid}").status_code == 200


def test_v3_translation_shapes():
    """Pure functions: connector-style args -> v3 bodies."""
    from src import ahrefs_v3 as v
    assert v._br_entity({"keywords": ["Acme"], "urls": ["acme.com"], "mode": "subdomains"}) == \
        {"names": ["Acme"], "url_groups": [{"target": "acme.com", "scope": "subdomains"}]}
    w = v._where({"match_type": "all", "rules": [
        {"location": "response", "op": "contains_phrase", "terms": ["acme"], "terms_match_type": "any"},
        {"location": "response", "op": "contains_phrase", "terms": ["crm"], "terms_match_type": "any"}]})
    assert w == {"and": [{"field": "response", "is": ["iphrase_match", "acme"]}, {"field": "response", "is": ["iphrase_match", "crm"]}]}
    assert v._where({"location": "content", "op": "not_contains_phrase", "terms": ["x"]}) == \
        {"not": {"field": "response", "is": ["iphrase_match", "x"]}}

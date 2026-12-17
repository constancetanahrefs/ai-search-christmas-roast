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


def test_cleanup_checks_pure_logic():
    """The four cleanup checks' decision logic on fake probes (no network)."""
    from applications import _ai_search_score_checks as ck
    assert ck.stem_of("www.judithstoop.com") == "judithstoop" and ck.stem_of("shop.example.co.uk") == "example"
    assert ck.squash("Judith Stoop") == "judithstoop"
    meta = {"country": "us", "worldwide": False}
    sites = [{"role": "brand", "name": "Acme", "domain": "acme.com", "keywords": ["Acme"]},
             {"role": "competitor", "name": "Ra", "domain": "ra.co", "keywords": ["Ra"]},
             {"role": "competitor", "name": "Tiny", "domain": "tiny.io", "keywords": ["Tiny"]}]
    probes = [
        {"traffic": 5000, "top_country": "de", "top_share": 90, "branded_volume": 900, "ai_total": 120, "ai": {}, "precision": 0.95, "judged": 10, "about": 9},
        {"traffic": 500000, "top_country": "de", "top_share": 60, "branded_volume": 1000, "ai_total": 9000, "ai": {"chatgpt": 4000, "aio": 5000},
         "precision": 0.1, "judged": 10, "about": 1, "generic": True, "proposed_name": "Resident Advisor", "category": "music"},
        {"traffic": 10, "top_country": "de", "top_share": 80, "branded_volume": 0, "ai_total": 0, "ai": {}},
    ]
    sugs = {g["key"]: g for g in ck.analyse(meta, sites, probes, [])}
    assert sugs["broad:ra.co"]["action"]["type"] == "rename_competitor" and sugs["broad:ra.co"]["action"]["name"] == "Resident Advisor"
    assert "strength:tiny.io" in sugs and sugs["strength:tiny.io"]["severity"] == "low"
    assert sugs["country:fit"]["action"] == {"type": "set_country", "country": "de", "label": "Set country to Germany"}
    # all competitors near zero -> the set-level warning
    probes[1].update(traffic=0, branded_volume=0, ai_total=0, precision=None, generic=False)
    keys = {g["key"] for g in ck.analyse(meta, sites, probes, [])}
    assert "strength:set" in keys

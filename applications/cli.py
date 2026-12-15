"""Command-line entry points. Run from the repo root.

  python -m applications.cli score <submission_id> [snapshot_id]   # fetch data + score one submission (new snapshot)
  python -m applications.cli enrich <snapshot_id> [module ...]     # report extras for a finished snapshot
  python -m applications.cli enrich <snapshot_id> p1_answer_topics # just the per-answer topic labels
  python -m applications.cli advice [snapshot_id ...]             # "Top priorities" advice (needs the blog library)

The web app starts the same commands as detached subprocesses (Score / Enrich buttons).
Scoring a submission: ~60 Ahrefs calls and ~$0.35 of LLM for a 6-site set with 200-answer pools,
10-15 min. Re-scoring the same day reuses cached Ahrefs calls and previous answer readings (~$0.01).
"""
import json
import sys


def main(argv):
    if not argv or argv[0] not in ("score", "enrich", "advice"):
        print(__doc__)
        return 2
    cmd, rest = argv[0], argv[1:]
    if cmd == "score":
        from applications import _ai_search_score_scoring as sc
        sc.Base.metadata.create_all(bind=__import__("src.db", fromlist=["engine"]).engine)
        snap = int(rest[1]) if len(rest) > 1 else None
        print("snapshot", sc.score_submission(int(rest[0]), who="cli", snap_id=snap))
        return 0
    if cmd == "enrich":
        from applications import _ai_search_score_enrich as en
        en.ensure_table()
        sid = int(rest[0])
        if rest[1:] == ["p1_answer_topics"]:
            print(json.dumps(en.run_answer_topics(sid)))
            return 0
        st = en.enrich_snapshot(sid, rest[1:] or None)
        print(json.dumps({k: st.get(k) for k in ("calls", "cached", "llm_calls", "llm_cost", "errors", "total")}))
        return 0
    from applications import _ai_search_score_blog as bl
    bl.ensure_table()
    bl.backfill([int(x) for x in rest] or None)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

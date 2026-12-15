"""DB layer for the public report portal. It reads ONLY the pub_* tables written by
scripts/publish_static.py, never the internal app's tables. Point PUBLIC_DATABASE_URL at a
database (or schema) separate from the internal app so a bug in the portal can't read raw data."""
import os
from sqlalchemy import create_engine
from sqlalchemy.orm import scoped_session, sessionmaker

URL = os.environ.get("PUBLIC_DATABASE_URL", "postgresql+psycopg2://localhost/ai_search_roast_public")
engine = create_engine(URL, future=True, pool_pre_ping=True)
db_session = scoped_session(sessionmaker(bind=engine, autoflush=False, future=True))


def init_db_app(app):
    @app.teardown_appcontext
    def _remove(_exc):
        db_session.remove()

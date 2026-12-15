"""Database layer: SQLAlchemy 2.x on PostgreSQL.

Every module imports `Base`, `engine`, `db_session` and `session_scope` from here.

- DATABASE_URL comes from the environment (see .env.example). Postgres is the only supported
  store: the code uses JSON columns, `ILIKE`, and `json ->> 'key'` expressions (SQLAlchemy JSON
  `.as_string()`), which SQLite does not handle the same way. Don't swap in SQLite "to try it out".
- Tables are created with `Base.metadata.create_all()` on startup (see `init_db_app`). That only
  ADDS missing tables. It does not add columns to existing tables or change types; for those, write
  a one-off `ALTER TABLE` (see docs/DATA.md, "Schema changes").
- `db_session` is request-scoped (Flask). Background threads and CLI jobs must use
  `with session_scope() as s:` instead: a scoped session used from another thread raises or,
  worse, silently shares state.
"""
import os
from contextlib import contextmanager

from sqlalchemy import create_engine
from sqlalchemy.orm import DeclarativeBase, scoped_session, sessionmaker

DATABASE_URL = os.environ.get("DATABASE_URL", "postgresql+psycopg2://localhost/ai_search_roast")

# pool_pre_ping: drop dead connections after a Postgres restart instead of failing the next request.
engine = create_engine(DATABASE_URL, future=True, pool_pre_ping=True,
                       pool_size=int(os.environ.get("DB_POOL_SIZE", "10")), max_overflow=10)


class Base(DeclarativeBase):
    pass


SessionLocal = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False, future=True)
db_session = scoped_session(SessionLocal)


@contextmanager
def session_scope():
    """Use in background code (threads, CLI jobs): commits on exit, rolls back on error."""
    session = SessionLocal()
    try:
        yield session
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()


def init_db_app(app):
    """Bind request-scoped sessions to the Flask app and create any missing tables."""
    @app.teardown_appcontext
    def _remove_session(_exc):
        db_session.remove()

    Base.metadata.create_all(engine)

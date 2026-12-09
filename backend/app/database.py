import os
from sqlalchemy import create_engine, event
from sqlalchemy.orm import declarative_base, sessionmaker

BASE_DIR = os.path.abspath(os.path.dirname(os.path.dirname(os.path.dirname(__file__))))
DEFAULT_DB_PATH = os.path.join(BASE_DIR, "f1_telemetry_v3.db")
CAPTURES_DIR = os.environ.get("F1_TELEMETRY_CAPTURES_DIR", os.path.join(BASE_DIR, "captures"))
DATABASE_URL = os.environ.get("F1_TELEMETRY_DB_URL", f"sqlite:///{DEFAULT_DB_PATH}")


def _set_sqlite_pragmas(dbapi_connection, _connection_record):
    cursor = dbapi_connection.cursor()
    cursor.execute("PRAGMA foreign_keys = ON")
    cursor.execute("PRAGMA journal_mode = WAL")
    cursor.execute("PRAGMA synchronous = NORMAL")
    cursor.execute("PRAGMA busy_timeout = 5000")
    cursor.execute("PRAGMA temp_store = MEMORY")
    cursor.execute("PRAGMA cache_size = -16000")
    cursor.close()


def attach_sqlite_pragmas(eng) -> None:
    if eng.url.get_backend_name() == "sqlite":
        event.listen(eng, "connect", _set_sqlite_pragmas)


def create_db_engine(url: str = DATABASE_URL):
    connect_args = {"check_same_thread": False, "timeout": 15} if url.startswith("sqlite") else {}
    eng = create_engine(url, connect_args=connect_args)
    attach_sqlite_pragmas(eng)
    return eng


engine = create_db_engine(DATABASE_URL)
SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)
Base = declarative_base()


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()

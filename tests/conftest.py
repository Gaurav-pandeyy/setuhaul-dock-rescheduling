import os
from urllib.parse import urlparse
import pytest
from psycopg import connect
from psycopg.rows import dict_row
from setuhaul.config import settings

@pytest.fixture(scope="session", autouse=True)
def local_database_only():
    url = os.getenv("DATABASE_URL") or settings.database_url
    host = urlparse(url).hostname
    if host not in {"localhost", "127.0.0.1", "::1", "db", "postgres"}:
        pytest.exit("Tests refused: DATABASE_URL must point to localhost or the Compose db service", returncode=2)


@pytest.fixture
def pg():
    url=os.getenv("DATABASE_URL") or settings.database_url
    try:
        conn=connect(url,connect_timeout=2,row_factory=dict_row)
    except Exception as exc:
        if os.getenv("SETUHAUL_TEST_LIVE") == "1":
            pytest.fail(f"required local PostgreSQL unavailable: {type(exc).__name__}")
        pytest.skip(f"local PostgreSQL unavailable: {type(exc).__name__}")
    try:
        yield conn
    finally:
        conn.close()

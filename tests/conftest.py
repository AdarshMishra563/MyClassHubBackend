"""Runs against the Neon database in .env, but only inside the schema mch_test, which is created and dropped here."""

import os
import time
import uuid
from pathlib import Path

import psycopg
import pytest
from dotenv import dotenv_values

SCHEMA = "mch_test"
ROOT = Path(__file__).resolve().parent.parent
DIRECT = dotenv_values(ROOT / ".env").get("DATABASE_URL_DIRECT") or os.environ["DATABASE_URL_DIRECT"]
TEST_URL = DIRECT + ("&" if "?" in DIRECT else "?") + f"options=-csearch_path%3D{SCHEMA}"
ISSUER = "https://clerk.test"
ADMIN, ADMIN_PASSWORD = "boss@example.com", "Short-1"

os.environ.update(
    DATABASE_URL=TEST_URL,
    DATABASE_URL_DIRECT=TEST_URL,
    APP_ENV="development",
    CLERK_ISSUER=ISSUER,
    CLERK_AUTHORIZED_PARTIES="",
    ADMIN_USERNAME="Boss@Example.com",
    ADMIN_PASSWORD=ADMIN_PASSWORD,
    ADMIN_MUST_CHANGE="false",
    ADMIN_LOGIN_FILE=str(Path(__file__).parent / "never-written.txt"),
    CORS_ORIGINS="",
)

import jwt  # noqa: E402
from cryptography.hazmat.primitives.asymmetric import rsa  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import text  # noqa: E402
from sqlalchemy.orm import Session  # noqa: E402

from app import clerk  # noqa: E402
from app.db import engine  # noqa: E402
from app.main import app  # noqa: E402

KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
KID = "test-key"


def jwk(key=KEY, kid=KID) -> dict:
    data = jwt.algorithms.RSAAlgorithm.to_jwk(key.public_key(), as_dict=True)
    return {**data, "kid": kid, "use": "sig", "alg": "RS256"}


def token(sub="user_x", key=KEY, kid=KID, alg="RS256", drop=(), **claims) -> str:
    now = int(time.time())
    payload = {"sub": sub, "iss": ISSUER, "iat": now - 5, "nbf": now - 5, "exp": now + 3600, **claims}
    payload = {k: v for k, v in payload.items() if k not in drop}
    return jwt.encode(payload, key, algorithm=alg, headers={"kid": kid} if kid else {})


def auth(value: str) -> dict:
    return {"Authorization": f"Bearer {value}"}


@pytest.fixture(scope="session", autouse=True)
def schema():
    with psycopg.connect(DIRECT, autocommit=True) as conn:
        conn.execute(f"DROP SCHEMA IF EXISTS {SCHEMA} CASCADE")
        conn.execute(f"CREATE SCHEMA {SCHEMA}")
    with engine.connect() as conn:
        assert conn.scalar(text("SELECT current_schema()")) == SCHEMA
    clerk.keystore.fetch = lambda: {"keys": [jwk()]}
    clerk.keystore.reset()
    yield
    engine.dispose()
    with psycopg.connect(DIRECT, autocommit=True) as conn:
        conn.execute(f"DROP SCHEMA IF EXISTS {SCHEMA} CASCADE")


@pytest.fixture(scope="session")
def client(schema):
    with TestClient(app) as c:
        yield c


@pytest.fixture
def db(client):
    with Session(engine) as s:
        yield s


class Api:
    """Calls /v1 as one person and checks the status."""

    def __init__(self, client, headers):
        self.client, self.headers = client, headers

    def __call__(self, method, path, want=200, json=None, **params):
        r = self.client.request(method, "/v1" + path, json=json, params=params or None, headers=self.headers)
        assert r.status_code == want, f"{method} {path}: {r.status_code} {r.text[:300]}"
        if want >= 400:
            return r.json()["error"]["code"]
        return r.json() if r.content and "json" in r.headers["content-type"] else r.content


def new_owner(client, sample: bool, name: str, **extra) -> Api:
    api = Api(client, auth(token(f"user_{uuid.uuid4().hex}")))
    body = {
        "name": name,
        "phone": "98765 43210",
        "business": {"name": f"{name} Classes", "category": "Yoga"},
        "withSampleData": sample,
        **extra,
    }
    out = api("POST", "/me/complete-profile", 201, body)
    api.user, api.business = out["user"], out["business"]
    api.b = f"/businesses/{out['business']['id']}"
    return api


@pytest.fixture(scope="session")
def alice(client):
    return new_owner(client, True, "Alice", email="alice@example.com")


@pytest.fixture(scope="session")
def bob(client):
    return new_owner(client, False, "Bob")


@pytest.fixture(scope="session")
def admin(client):
    r = client.post("/v1/admin/login", json={"username": "BOSS@example.com", "password": ADMIN_PASSWORD})
    assert r.status_code == 200, r.text
    assert r.json()["admin"]["mustChangePassword"] is False
    return Api(client, auth(r.json()["token"]))

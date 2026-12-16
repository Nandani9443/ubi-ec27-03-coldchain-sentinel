"""Authentication tests bound only to the isolated rollback test database."""

from __future__ import annotations

from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
import builtins
from threading import Barrier
from uuid import uuid4

import jwt
import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, delete, select
from sqlalchemy.orm import Session

from coldchain_sentinel.api.dependencies import get_db_session, require_approver
from coldchain_sentinel.api.main import app
from coldchain_sentinel.api.security import (
    AuthenticationConfigurationError,
    create_access_token,
    generate_refresh_token,
    get_jwt_settings,
    hash_refresh_token,
)
from coldchain_sentinel.database.models import RefreshToken, User
from scripts import seed_demo_users

_JWT_SECRET = "test-only-secret-key-that-is-at-least-32-bytes-long"


@pytest.fixture
def auth_client(isolated_postgres_connection, monkeypatch):  # noqa: ANN001
    """Override API sessions with the fail-closed isolated test connection."""
    monkeypatch.setenv("JWT_SECRET_KEY", _JWT_SECRET)
    monkeypatch.setenv("JWT_ACCESS_TOKEN_EXPIRE_MINUTES", "30")
    monkeypatch.setenv("JWT_REFRESH_TOKEN_EXPIRE_DAYS", "7")
    session = Session(
        bind=isolated_postgres_connection,
        join_transaction_mode="create_savepoint",
    )

    def override_session() -> Iterator[Session]:
        yield session

    app.dependency_overrides[get_db_session] = override_session
    try:
        with TestClient(app) as client:
            yield client, session
    finally:
        app.dependency_overrides.pop(get_db_session, None)
        session.close()


def _register(client: TestClient, email: str = "standard@example.com"):
    return client.post(
        "/auth/register",
        json={
            "full_name": "Test User",
            "email": email,
            "password": "correct horse battery staple",
        },
    )


def _login(client: TestClient, email: str = "standard@example.com") -> dict[str, object]:
    response = client.post(
        "/auth/login",
        data={"username": email, "password": "correct horse battery staple"},
    )
    assert response.status_code == 200
    return response.json()


def test_registration_creates_standard_user_with_argon2_hash(auth_client) -> None:
    client, session = auth_client
    password = "correct horse battery staple"

    response = _register(client)

    assert response.status_code == 201
    assert "password_hash" not in response.json()
    assert "password" not in response.json()
    body = response.json()
    assert body["email"] == "standard@example.com"
    assert body["role"] == "STANDARD_USER"
    user = session.scalar(select(User).where(User.email == body["email"]))
    assert user is not None
    assert user.password_hash.startswith("$argon2id$")
    assert user.password_hash != password


def test_duplicate_email_is_rejected_case_insensitively(auth_client) -> None:
    client, _ = auth_client

    assert _register(client, "Duplicate@example.com").status_code == 201
    response = _register(client, "duplicate@EXAMPLE.com")

    assert response.status_code == 409


def test_public_registration_cannot_assign_approver_role(auth_client) -> None:
    client, _ = auth_client

    response = client.post(
        "/auth/register",
        json={
            "full_name": "Attempted Approver",
            "email": "attempt@example.com",
            "password": "correct horse battery staple",
            "role": "APPROVER",
        },
    )

    assert response.status_code == 422


def test_registration_rejects_short_password(auth_client) -> None:
    client, _ = auth_client

    response = client.post(
        "/auth/register",
        json={
            "full_name": "Short Password",
            "email": "short@example.com",
            "password": "too-short",
        },
    )

    assert response.status_code == 422


def test_login_returns_access_token_and_current_user(auth_client) -> None:
    client, session = auth_client
    _register(client)

    response = client.post(
        "/auth/login",
        data={"username": "STANDARD@example.com", "password": "correct horse battery staple"},
    )

    assert response.status_code == 200
    token_body = response.json()
    assert token_body["token_type"] == "bearer"
    assert token_body["expires_in"] == 1800
    assert token_body["refresh_token_expires_in"] == 7 * 86400
    user = session.scalar(select(User).where(User.email == "standard@example.com"))
    assert user is not None
    refresh_rows = session.scalars(
        select(RefreshToken).where(RefreshToken.user_id == user.user_id)
    ).all()
    assert len(refresh_rows) == 1
    assert refresh_rows[0].token_hash == hash_refresh_token(token_body["refresh_token"])
    assert refresh_rows[0].token_hash != token_body["refresh_token"]
    current = client.get(
        "/auth/me",
        headers={"Authorization": f"Bearer {token_body['access_token']}"},
    )
    assert current.status_code == 200
    assert current.json()["email"] == "standard@example.com"
    assert current.json()["role"] == "STANDARD_USER"
    assert "password_hash" not in current.json()


@pytest.mark.parametrize(
    "email,password",
    [
        ("standard@example.com", "wrong password value"),
        ("missing@example.com", "correct horse battery staple"),
    ],
)
def test_login_rejects_invalid_credentials(auth_client, email: str, password: str) -> None:
    client, _ = auth_client
    if email == "standard@example.com":
        _register(client)

    response = client.post(
        "/auth/login",
        data={"username": email, "password": password},
    )

    assert response.status_code == 401
    assert response.json()["detail"] == "Incorrect email or password"


@pytest.mark.parametrize("token_kind", ["expired", "invalid_signature", "malformed"])
def test_current_user_rejects_invalid_tokens(auth_client, token_kind: str) -> None:
    client, _ = auth_client
    now = datetime.now(UTC)
    if token_kind == "expired":
        token = jwt.encode(
            {
                "sub": "1",
                "iat": now - timedelta(minutes=10),
                "exp": now - timedelta(minutes=1),
                "iss": "coldchain-sentinel",
                "token_use": "access",
            },
            _JWT_SECRET,
            algorithm="HS256",
        )
    elif token_kind == "invalid_signature":
        token = jwt.encode(
            {
                "sub": "1",
                "iat": now,
                "exp": now + timedelta(minutes=5),
                "iss": "coldchain-sentinel",
                "token_use": "access",
            },
            "different-test-secret-key-that-is-at-least-32-bytes",
            algorithm="HS256",
        )
    else:
        token = "not-a-jwt"

    response = client.get(
        "/auth/me",
        headers={"Authorization": f"Bearer {token}"},
    )

    assert response.status_code == 401
    assert response.headers["www-authenticate"] == "Bearer"


def test_current_user_rejects_inactive_account(auth_client) -> None:
    client, session = auth_client
    user = User(
        full_name="Inactive User",
        email="inactive@example.com",
        password_hash="unused",
        role="STANDARD_USER",
        is_active=False,
    )
    session.add(user)
    session.flush()
    token = create_access_token(user.user_id)

    response = client.get(
        "/auth/me",
        headers={"Authorization": f"Bearer {token}"},
    )

    assert response.status_code == 401
    assert response.json()["detail"] == "Invalid or inactive user"


def test_current_user_requires_authentication(auth_client) -> None:
    client, _ = auth_client

    response = client.get("/auth/me")

    assert response.status_code == 401
    assert response.headers["www-authenticate"] == "Bearer"


def test_approver_dependency_denies_standard_user_and_accepts_approver() -> None:
    standard_user = User(
        user_id=1,
        full_name="Standard User",
        email="standard@example.com",
        password_hash="not returned",
        role="STANDARD_USER",
        is_active=True,
    )
    approver = User(
        user_id=2,
        full_name="QA Approver",
        email="approver@example.com",
        password_hash="not returned",
        role="APPROVER",
        is_active=True,
    )

    with pytest.raises(HTTPException) as error:
        require_approver(standard_user)
    assert error.value.status_code == 403
    assert require_approver(approver) is approver


def test_refresh_rotates_token_and_invalidates_previous(auth_client) -> None:
    client, session = auth_client
    _register(client)
    login_tokens = _login(client)

    response = client.post(
        "/auth/refresh",
        json={"refresh_token": login_tokens["refresh_token"]},
    )

    assert response.status_code == 200
    next_tokens = response.json()
    assert next_tokens["refresh_token"] != login_tokens["refresh_token"]
    assert next_tokens["access_token"] != login_tokens["access_token"]
    assert next_tokens["refresh_token_expires_in"] == 7 * 86400
    session.expire_all()
    user = session.scalar(select(User).where(User.email == "standard@example.com"))
    assert user is not None
    records = session.scalars(
        select(RefreshToken)
        .where(RefreshToken.user_id == user.user_id)
        .order_by(RefreshToken.token_id)
    ).all()
    assert len(records) == 2
    assert records[0].revoked_at is not None
    assert records[1].revoked_at is None
    assert records[0].family_id == records[1].family_id


def test_reuse_of_rotated_token_revokes_its_entire_family(auth_client) -> None:
    client, session = auth_client
    _register(client)
    first = _login(client)
    second_response = client.post(
        "/auth/refresh", json={"refresh_token": first["refresh_token"]}
    )
    assert second_response.status_code == 200
    second = second_response.json()

    reused = client.post(
        "/auth/refresh", json={"refresh_token": first["refresh_token"]}
    )

    assert reused.status_code == 401
    session.expire_all()
    user = session.scalar(select(User).where(User.email == "standard@example.com"))
    assert user is not None
    family_rows = session.scalars(
        select(RefreshToken)
        .where(RefreshToken.user_id == user.user_id)
        .order_by(RefreshToken.token_id)
    ).all()
    assert len(family_rows) == 2
    assert all(row.revoked_at is not None for row in family_rows)
    descendant = client.post(
        "/auth/refresh", json={"refresh_token": second["refresh_token"]}
    )
    assert descendant.status_code == 401


def test_expired_and_unknown_refresh_tokens_are_rejected(auth_client) -> None:
    client, session = auth_client
    _register(client)
    user = session.scalar(select(User).where(User.email == "standard@example.com"))
    assert user is not None
    now = datetime.now(UTC)
    expired_raw = generate_refresh_token()
    expired_record = RefreshToken(
        user_id=user.user_id,
        token_hash=hash_refresh_token(expired_raw),
        family_id="expired-family",
        created_at=now - timedelta(days=8),
        expires_at=now - timedelta(seconds=1),
    )
    session.add(expired_record)
    session.flush()

    expired_response = client.post(
        "/auth/refresh", json={"refresh_token": expired_raw}
    )
    invalid_response = client.post(
        "/auth/refresh", json={"refresh_token": "not-a-valid-token"}
    )

    assert expired_response.status_code == 401
    assert invalid_response.status_code == 401
    session.expire_all()
    stored = session.get(RefreshToken, expired_record.token_id)
    assert stored is not None and stored.revoked_at is not None


def test_logout_revokes_token_and_prevents_refresh(auth_client) -> None:
    client, session = auth_client
    _register(client)
    tokens = _login(client)

    logout_response = client.post(
        "/auth/logout", json={"refresh_token": tokens["refresh_token"]}
    )
    refresh_response = client.post(
        "/auth/refresh", json={"refresh_token": tokens["refresh_token"]}
    )

    assert logout_response.status_code == 204
    assert refresh_response.status_code == 401
    session.expire_all()
    record = session.scalar(
        select(RefreshToken).where(
            RefreshToken.token_hash == hash_refresh_token(tokens["refresh_token"])
        )
    )
    assert record is not None and record.revoked_at is not None


def test_inactive_user_cannot_refresh_and_family_is_revoked(auth_client) -> None:
    client, session = auth_client
    _register(client)
    tokens = _login(client)
    user = session.scalar(select(User).where(User.email == "standard@example.com"))
    assert user is not None
    user.is_active = False
    session.commit()

    response = client.post(
        "/auth/refresh", json={"refresh_token": tokens["refresh_token"]}
    )

    assert response.status_code == 401
    session.expire_all()
    record = session.scalar(
        select(RefreshToken).where(
            RefreshToken.token_hash == hash_refresh_token(tokens["refresh_token"])
        )
    )
    assert record is not None and record.revoked_at is not None


def test_access_token_expiry_rejects_values_over_24_hours(monkeypatch) -> None:
    monkeypatch.setenv("JWT_SECRET_KEY", _JWT_SECRET)
    monkeypatch.setenv("JWT_ACCESS_TOKEN_EXPIRE_MINUTES", "1441")

    with pytest.raises(AuthenticationConfigurationError, match="1440"):
        get_jwt_settings()


def test_seed_script_rejects_invalid_email_before_password_prompt(monkeypatch) -> None:
    answers = iter(["Demo User", "not-an-email"])
    monkeypatch.setattr(builtins, "input", lambda _prompt: next(answers))
    monkeypatch.setattr(
        seed_demo_users,
        "getpass",
        lambda _prompt: pytest.fail("Password prompt should not run for invalid email"),
    )

    with pytest.raises(ValueError, match="valid email address"):
        seed_demo_users._prompt_user("STANDARD_USER")


@pytest.fixture
def concurrent_refresh_context(isolated_postgres_connection, monkeypatch):  # noqa: ANN001
    """Provide committed unique records and independent sessions on test PG only."""
    monkeypatch.setenv("JWT_SECRET_KEY", _JWT_SECRET)
    monkeypatch.setenv("JWT_ACCESS_TOKEN_EXPIRE_MINUTES", "30")
    monkeypatch.setenv("JWT_REFRESH_TOKEN_EXPIRE_DAYS", "7")
    engine = create_engine(isolated_postgres_connection.engine.url, pool_pre_ping=True)
    email = f"refresh-race-{uuid4().hex}@example.com"
    family_id = str(uuid4())
    raw_token = generate_refresh_token()
    now = datetime.now(UTC)

    with Session(engine) as setup_session, setup_session.begin():
        user = User(
            full_name="Refresh Race Test",
            email=email,
            password_hash="unused-test-hash",
            role="STANDARD_USER",
            is_active=True,
        )
        setup_session.add(user)
        setup_session.flush()
        user_id = user.user_id
        setup_session.add(
            RefreshToken(
                user_id=user_id,
                token_hash=hash_refresh_token(raw_token),
                family_id=family_id,
                expires_at=now + timedelta(days=7),
            )
        )

    def override_session() -> Iterator[Session]:
        with Session(engine) as request_session:
            yield request_session

    app.dependency_overrides[get_db_session] = override_session
    try:
        yield engine, user_id, family_id, raw_token
    finally:
        app.dependency_overrides.pop(get_db_session, None)
        with engine.begin() as connection:
            connection.execute(
                delete(RefreshToken).where(RefreshToken.family_id == family_id)
            )
            connection.execute(delete(User).where(User.user_id == user_id))
        engine.dispose()


def _simultaneous_refreshes(tokens: tuple[str, str]) -> tuple[tuple[int, dict], ...]:
    barrier = Barrier(2)

    def submit(token: str) -> tuple[int, dict]:
        with TestClient(app) as client:
            barrier.wait(timeout=10)
            response = client.post("/auth/refresh", json={"refresh_token": token})
            return response.status_code, response.json() if response.content else {}

    with ThreadPoolExecutor(max_workers=2) as executor:
        futures = [executor.submit(submit, token) for token in tokens]
        return tuple(future.result(timeout=30) for future in futures)


def _assert_family_revoked(engine, family_id: str) -> None:  # noqa: ANN001
    with Session(engine) as session:
        rows = session.scalars(
            select(RefreshToken).where(RefreshToken.family_id == family_id)
        ).all()
        assert len(rows) >= 2
        assert all(row.revoked_at is not None for row in rows)


def test_simultaneous_refreshes_with_same_token_revoke_family(
    concurrent_refresh_context,
) -> None:
    engine, _user_id, family_id, raw_token = concurrent_refresh_context

    results = _simultaneous_refreshes((raw_token, raw_token))

    assert sorted(status_code for status_code, _body in results) == [200, 401]
    _assert_family_revoked(engine, family_id)


def test_revoked_ancestor_replay_racing_descendant_refresh_revokes_family(
    concurrent_refresh_context,
) -> None:
    engine, _user_id, family_id, ancestor_token = concurrent_refresh_context
    with TestClient(app) as client:
        rotation = client.post(
            "/auth/refresh", json={"refresh_token": ancestor_token}
        )
    assert rotation.status_code == 200
    descendant_token = rotation.json()["refresh_token"]

    results = _simultaneous_refreshes((ancestor_token, descendant_token))

    assert results[0][0] == 401
    assert results[1][0] in {200, 401}
    _assert_family_revoked(engine, family_id)

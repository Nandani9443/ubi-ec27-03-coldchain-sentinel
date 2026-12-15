"""Registration, OAuth2 password login and current-user routes."""

from datetime import UTC, datetime, timedelta
from uuid import uuid4

from fastapi import APIRouter, Depends, HTTPException, Response, status
from fastapi.security import OAuth2PasswordRequestForm
from sqlalchemy import func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from coldchain_sentinel.api.auth_schemas import (
    AccessTokenResponse,
    RegistrationRequest,
    RefreshTokenRequest,
    UserResponse,
)
from coldchain_sentinel.api.dependencies import get_current_user, get_db_session
from coldchain_sentinel.api.security import (
    create_access_token,
    generate_refresh_token,
    get_jwt_settings,
    hash_password,
    hash_refresh_token,
    verify_password,
)
from coldchain_sentinel.database.models import RefreshToken, User

router = APIRouter(prefix="/auth", tags=["authentication"])


@router.post(
    "/register",
    response_model=UserResponse,
    status_code=status.HTTP_201_CREATED,
)
def register(
    request: RegistrationRequest,
    session: Session = Depends(get_db_session),
) -> User:
    """Register a STANDARD_USER account; public callers cannot choose a role."""
    email = str(request.email).strip().lower()
    full_name = request.full_name.strip()
    if not full_name:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="full_name must contain a non-whitespace character",
        )
    existing = session.scalar(
        select(User).where(func.lower(User.email) == email)
    )
    if existing is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="An account with this email already exists",
        )

    user = User(
        full_name=full_name,
        email=email,
        password_hash=hash_password(request.password.get_secret_value()),
        role="STANDARD_USER",
        is_active=True,
    )
    try:
        # A savepoint makes uniqueness races recoverable without discarding an
        # enclosing transaction, including the rollback-only test transaction.
        with session.begin_nested():
            session.add(user)
            session.flush()
    except IntegrityError:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="An account with this email already exists",
        ) from None
    session.commit()
    session.refresh(user)
    return user


@router.post("/login", response_model=AccessTokenResponse)
def login(
    credentials: OAuth2PasswordRequestForm = Depends(),
    session: Session = Depends(get_db_session),
) -> AccessTokenResponse:
    """Exchange OAuth2 form credentials for a signed bearer access token."""
    email = credentials.username.strip().lower()
    user = session.scalar(select(User).where(func.lower(User.email) == email))
    if (
        user is None
        or not user.is_active
        or not verify_password(credentials.password, user.password_hash)
    ):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Incorrect email or password",
            headers={"WWW-Authenticate": "Bearer"},
        )

    settings = get_jwt_settings()
    now = datetime.now(UTC)
    refresh_token = generate_refresh_token()
    access_token = create_access_token(user.user_id)
    session.add(
        RefreshToken(
            user_id=user.user_id,
            token_hash=hash_refresh_token(refresh_token),
            family_id=str(uuid4()),
            expires_at=now + timedelta(days=settings.refresh_token_expire_days),
        )
    )
    session.commit()
    return AccessTokenResponse(
        access_token=access_token,
        refresh_token=refresh_token,
        expires_in=settings.access_token_expire_minutes * 60,
        refresh_token_expires_in=settings.refresh_token_expire_days * 86400,
    )


def _unauthorized_refresh() -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Invalid, expired, or revoked refresh token",
        headers={"WWW-Authenticate": "Bearer"},
    )


def _revoke_refresh_family(
    session: Session,
    family_id: str,
    revoked_at: datetime,
) -> None:
    session.execute(
        update(RefreshToken)
        .where(
            RefreshToken.family_id == family_id,
            RefreshToken.revoked_at.is_(None),
        )
        .values(revoked_at=revoked_at)
    )
    session.commit()


@router.post("/refresh", response_model=AccessTokenResponse)
def refresh_access_token(
    request: RefreshTokenRequest,
    session: Session = Depends(get_db_session),
) -> AccessTokenResponse:
    """Rotate a refresh credential and issue a new access token."""
    raw_token = request.refresh_token.get_secret_value()
    token_hash = hash_refresh_token(raw_token)
    token_reference = session.scalar(
        select(RefreshToken)
        .where(RefreshToken.token_hash == token_hash)
    )
    if token_reference is None:
        raise _unauthorized_refresh()

    # Serialize all refreshes for this user before locking a token row. Without
    # this common lock, a replay and a concurrent child-token rotation could race
    # and leave a newly rotated descendant active after family revocation.
    user = session.scalar(
        select(User)
        .where(User.user_id == token_reference.user_id)
        .with_for_update()
    )
    token_record = session.scalar(
        select(RefreshToken)
        .where(RefreshToken.token_id == token_reference.token_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if token_record is None:
        raise _unauthorized_refresh()

    now = datetime.now(UTC)
    if token_record.revoked_at is not None:
        _revoke_refresh_family(session, token_record.family_id, now)
        raise _unauthorized_refresh()
    if token_record.expires_at <= now:
        token_record.revoked_at = now
        session.commit()
        raise _unauthorized_refresh()

    if user is None or not user.is_active:
        _revoke_refresh_family(session, token_record.family_id, now)
        raise _unauthorized_refresh()

    settings = get_jwt_settings()
    next_raw_token = generate_refresh_token()
    access_token = create_access_token(user.user_id)
    token_record.revoked_at = now
    session.add(
        RefreshToken(
            user_id=user.user_id,
            token_hash=hash_refresh_token(next_raw_token),
            family_id=token_record.family_id,
            expires_at=now + timedelta(days=settings.refresh_token_expire_days),
        )
    )
    session.commit()
    return AccessTokenResponse(
        access_token=access_token,
        refresh_token=next_raw_token,
        expires_in=settings.access_token_expire_minutes * 60,
        refresh_token_expires_in=settings.refresh_token_expire_days * 86400,
    )


@router.post("/logout", status_code=status.HTTP_204_NO_CONTENT)
def logout(
    request: RefreshTokenRequest,
    session: Session = Depends(get_db_session),
) -> Response:
    """Revoke the supplied refresh token; repeated logout is idempotent."""
    token_record = session.scalar(
        select(RefreshToken)
        .where(
            RefreshToken.token_hash
            == hash_refresh_token(request.refresh_token.get_secret_value())
        )
        .with_for_update()
    )
    if token_record is None:
        raise _unauthorized_refresh()
    if token_record.revoked_at is None:
        token_record.revoked_at = datetime.now(UTC)
        session.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get("/me", response_model=UserResponse)
def current_user(user: User = Depends(get_current_user)) -> User:
    """Return the authenticated active user's public account fields."""
    return user

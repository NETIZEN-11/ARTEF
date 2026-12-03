import base64
import hashlib
import re
import secrets
from datetime import UTC, datetime, timedelta
from urllib.parse import urlencode, urlparse
from uuid import UUID, uuid4

import httpx
from fastapi import APIRouter, Depends, HTTPException, Request, Response
from jose import JWTError, jwt
from pydantic import BaseModel, EmailStr
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.responses import RedirectResponse

from app.api.deps import get_current_active_user, get_db, get_user_repo
from app.core.exceptions import AuthenticationError
from app.core.logging import get_logger
from app.core.password_policy import validate_password_strength
from app.core.security import (
    TokenData,
    create_access_token,
    create_refresh_token,
    decode_refresh_token,
    get_password_hash,
    get_scopes_for_roles,
    needs_rehash,
    resolve_user_roles,
    verify_password,
)
from app.models.oidc import OIDCIdentity, OIDCLoginState
from app.models.user import RefreshTokenRecord, Role, User
from app.repositories.oidc import OIDCIdentityRepository, OIDCLoginStateRepository
from app.repositories.users import RefreshTokenRepository, RoleRepository, UserRepository

router = APIRouter()
logger = get_logger(__name__)


class LoginRequest(BaseModel):
    username: str
    password: str


class TokenResponse(BaseModel):
    access_token: str
    refresh_token: str | None = None
    token_type: str = "bearer"
    expires_in: int


class RefreshRequest(BaseModel):
    refresh_token: str | None = None


class RegisterRequest(BaseModel):
    email: EmailStr
    username: str
    password: str
    full_name: str | None = None


class OIDCCallbackRequest(BaseModel):
    code: str
    state: str


REFRESH_COOKIE_NAME = "artef_refresh_token"
OIDC_STATE_LIFETIME = timedelta(minutes=5)


def _oidc_settings():
    from app.core.config import get_settings

    settings = get_settings()
    if not settings.OIDC_ENABLED:
        raise HTTPException(status_code=404, detail="OIDC sign-in is disabled")
    if not all(
        (
            settings.OIDC_ISSUER_URL,
            settings.OIDC_CLIENT_ID,
            settings.OIDC_CLIENT_SECRET,
            settings.OIDC_REDIRECT_URI,
        )
    ):
        raise HTTPException(status_code=500, detail="OIDC configuration is incomplete")
    return settings


def _oidc_origin(url: str) -> tuple[str, str, int | None]:
    parsed = urlparse(url)
    if (
        parsed.scheme not in {"https", "http"}
        or not parsed.hostname
        or parsed.username is not None
        or parsed.password is not None
        or parsed.fragment
    ):
        raise HTTPException(status_code=500, detail="Invalid OIDC endpoint configuration")
    return parsed.scheme, parsed.hostname.lower(), parsed.port


def _validate_oidc_endpoint(endpoint: str, issuer: str, *, production: bool) -> str:
    endpoint_origin = _oidc_origin(endpoint)
    issuer_origin = _oidc_origin(issuer)
    if endpoint_origin != issuer_origin or (production and endpoint_origin[0] != "https"):
        raise HTTPException(status_code=502, detail="OIDC metadata contains an untrusted endpoint")
    return endpoint


async def _get_oidc_metadata(settings) -> dict:
    issuer = settings.OIDC_ISSUER_URL.rstrip("/")
    if not issuer or (settings.is_production and not issuer.startswith("https://")):
        raise HTTPException(status_code=500, detail="Invalid OIDC issuer configuration")
    discovery_url = f"{issuer}/.well-known/openid-configuration"
    try:
        async with httpx.AsyncClient(timeout=10, follow_redirects=False) as client:
            response = await client.get(discovery_url)
            response.raise_for_status()
            metadata = response.json()
    except (httpx.HTTPError, ValueError) as error:
        logger.error("oidc_discovery_failed", issuer=issuer, error=str(error))
        raise HTTPException(status_code=502, detail="OIDC provider discovery failed") from error
    if not isinstance(metadata, dict) or metadata.get("issuer") != issuer:
        raise HTTPException(status_code=502, detail="OIDC issuer does not match discovery metadata")
    for endpoint_name in ("authorization_endpoint", "token_endpoint", "jwks_uri"):
        endpoint = metadata.get(endpoint_name)
        if not isinstance(endpoint, str):
            raise HTTPException(status_code=502, detail="OIDC metadata is missing required endpoints")
        _validate_oidc_endpoint(endpoint, issuer, production=settings.is_production)
    return metadata


def _pkce_challenge(verifier: str) -> str:
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    return base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")


async def _decode_oidc_identity(
    id_token: str,
    nonce: str,
    metadata: dict,
    client_id: str,
    client: httpx.AsyncClient,
) -> dict:
    try:
        header = jwt.get_unverified_header(id_token)
        algorithm = header.get("alg")
        key_id = header.get("kid")
        if algorithm not in {"RS256", "ES256"} or not isinstance(key_id, str):
            raise JWTError("Unsupported OIDC signing algorithm")
        response = await client.get(metadata["jwks_uri"])
        response.raise_for_status()
        keys = response.json().get("keys", [])
        key = next(
            (
                item for item in keys
                if item.get("kid") == key_id and item.get("use", "sig") == "sig"
            ),
            None,
        )
        if key is None:
            raise JWTError("OIDC signing key was not found")
        claims = jwt.decode(
            id_token,
            key,
            algorithms=[algorithm],
            audience=client_id,
            issuer=metadata["issuer"],
            options={"verify_at_hash": False},
        )
        if claims.get("nonce") != nonce:
            raise JWTError("OIDC nonce did not match")
        if not isinstance(claims.get("sub"), str) or claims.get("email_verified") is not True:
            raise JWTError("OIDC identity has no verified email or subject")
        if not isinstance(claims.get("email"), str) or "@" not in claims["email"]:
            raise JWTError("OIDC identity has an invalid email")
        return claims
    except (JWTError, httpx.HTTPError, ValueError, KeyError) as error:
        logger.warning("oidc_identity_validation_failed", error=str(error))
        raise HTTPException(status_code=401, detail="OIDC identity validation failed") from error


def _oidc_username(email: str) -> str:
    base = re.sub(r"[^a-zA-Z0-9._-]", "-", email.split("@", 1)[0]).strip(".-_")[:80]
    return base or f"oidc-{uuid4().hex[:12]}"


def _set_refresh_cookie(response: Response, token: str, *, clear: bool = False) -> None:
    from app.core.config import get_settings

    settings = get_settings()
    cookie_options = {
        "key": REFRESH_COOKIE_NAME,
        "path": f"{settings.API_V1_PREFIX}/auth",
        "httponly": True,
        "secure": settings.is_production,
        "samesite": "none" if settings.is_production else "lax",
    }
    if clear:
        response.delete_cookie(**cookie_options)
    else:
        response.set_cookie(
            **cookie_options,
            value=token,
            max_age=settings.JWT_REFRESH_TOKEN_EXPIRE_DAYS * 24 * 60 * 60,
        )


def _issue_persisted_refresh_token(
    db: AsyncSession,
    user_id: str,
    claims: dict,
    family_id: str | None = None,
) -> tuple[str, str, str]:
    from app.core.config import get_settings

    token_id = uuid4().hex
    family_id = family_id or uuid4().hex
    token = create_refresh_token(claims, token_id=token_id, family_id=family_id)
    db.add(
        RefreshTokenRecord(
            token_id=token_id,
            user_id=user_id,
            family_id=family_id,
            expires_at=datetime.now(UTC)
            + timedelta(days=get_settings().JWT_REFRESH_TOKEN_EXPIRE_DAYS),
        )
    )
    return token, token_id, family_id


@router.get("/oidc/availability")
async def oidc_availability():
    from app.core.config import get_settings

    return {"enabled": get_settings().OIDC_ENABLED}


@router.get("/oidc/start")
async def oidc_start(db: AsyncSession = Depends(get_db)):
    settings = _oidc_settings()
    if not settings.OIDC_REDIRECT_URI:
        raise HTTPException(status_code=500, detail="OIDC redirect URI is not configured")
    metadata = await _get_oidc_metadata(settings)
    state = secrets.token_urlsafe(32)
    nonce = secrets.token_urlsafe(32)
    verifier = secrets.token_urlsafe(64)
    state_hash = hashlib.sha256(state.encode("ascii")).hexdigest()
    db.add(
        OIDCLoginState(
            state_hash=state_hash,
            nonce=nonce,
            code_verifier=verifier,
            expires_at=datetime.now(UTC) + OIDC_STATE_LIFETIME,
        )
    )
    await db.flush()
    scopes = " ".join(
        scope for scope in re.split(r"[\s,]+", settings.OIDC_SCOPES.strip()) if scope
    )
    query = urlencode(
        {
            "client_id": settings.OIDC_CLIENT_ID,
            "response_type": "code",
            "redirect_uri": settings.OIDC_REDIRECT_URI,
            "scope": scopes,
            "state": state,
            "nonce": nonce,
            "code_challenge": _pkce_challenge(verifier),
            "code_challenge_method": "S256",
        }
    )
    separator = "&" if "?" in metadata["authorization_endpoint"] else "?"
    return RedirectResponse(
        f"{metadata['authorization_endpoint']}{separator}{query}",
        status_code=302,
    )


@router.post("/oidc/callback", response_model=TokenResponse)
async def oidc_callback(
    request: OIDCCallbackRequest,
    http_request: Request,
    response: Response,
    db: AsyncSession = Depends(get_db),
    user_repo: UserRepository = Depends(get_user_repo),
):
    settings = _oidc_settings()
    if len(request.state) > 256 or len(request.code) > 4096:
        raise AuthenticationError("Invalid OIDC callback")
    state_hash = hashlib.sha256(request.state.encode("ascii", errors="ignore")).hexdigest()
    login_state = await OIDCLoginStateRepository(db).consume(state_hash)
    if login_state is None:
        raise AuthenticationError("OIDC state is invalid, expired, or already used")

    metadata = await _get_oidc_metadata(settings)
    token_payload = {
        "grant_type": "authorization_code",
        "code": request.code,
        "redirect_uri": settings.OIDC_REDIRECT_URI,
        "client_id": settings.OIDC_CLIENT_ID,
        "client_secret": settings.OIDC_CLIENT_SECRET,
        "code_verifier": login_state.code_verifier,
    }
    try:
        async with httpx.AsyncClient(timeout=10, follow_redirects=False) as client:
            token_response = await client.post(metadata["token_endpoint"], data=token_payload)
            token_response.raise_for_status()
            token_data = token_response.json()
            id_token = token_data.get("id_token")
            if not isinstance(id_token, str):
                raise ValueError("OIDC token response did not contain an ID token")
            claims = await _decode_oidc_identity(
                id_token,
                login_state.nonce,
                metadata,
                settings.OIDC_CLIENT_ID,
                client,
            )
    except HTTPException:
        raise
    except (httpx.HTTPError, ValueError) as error:
        logger.error("oidc_token_exchange_failed", error=str(error))
        raise HTTPException(status_code=502, detail="OIDC token exchange failed") from error

    issuer = metadata["issuer"]
    identity_repo = OIDCIdentityRepository(db)
    identity = await identity_repo.get_by_issuer_subject(issuer, claims["sub"])
    if identity:
        user = await user_repo.get_with_roles(identity.user_id)
        if not user:
            raise AuthenticationError("OIDC account is no longer available")
    else:
        email = claims["email"].strip().lower()
        user = await user_repo.get_by_email(email)
        if user and not user.is_active:
            raise AuthenticationError("User account is disabled")
        if user:
            existing_identity = await identity_repo.get_by_issuer_user(issuer, str(user.id))
            if existing_identity:
                raise AuthenticationError("An OIDC identity is already linked to this account")
        elif settings.OIDC_AUTO_PROVISION:
            username_base = _oidc_username(email)
            username = username_base
            while await user_repo.get_by_username(username):
                username = f"{username_base[:70]}-{uuid4().hex[:8]}"
            role_repo = RoleRepository(db)
            viewer_role = await role_repo.get_by_name("viewer")
            if not viewer_role:
                viewer_role = await role_repo.create(
                    Role(name="viewer", description="Read-only access provisioned through OIDC")
                )
            user = await user_repo.create(
                User(
                    email=email,
                    username=username,
                    hashed_password=get_password_hash(secrets.token_urlsafe(48)),
                    full_name=claims.get("name"),
                    roles=[viewer_role],
                )
            )
        else:
            raise HTTPException(
                status_code=403,
                detail="No account is linked to this OIDC identity; contact an administrator",
            )
        await identity_repo.create(
            OIDCIdentity(issuer=issuer, subject=claims["sub"], user_id=str(user.id))
        )

    roles = resolve_user_roles(user)
    scopes = get_scopes_for_roles(roles)
    access_token = create_access_token(
        data={
            "sub": str(user.id),
            "username": user.username,
            "email": user.email,
            "roles": roles,
            "scopes": scopes,
        }
    )
    refresh_token, _, _ = _issue_persisted_refresh_token(
        db,
        str(user.id),
        {
            "sub": str(user.id),
            "username": user.username,
            "email": user.email,
            "roles": roles,
            "scopes": scopes,
        },
    )
    user.last_login = datetime.now(UTC)
    await db.commit()
    use_cookie = http_request.headers.get("x-refresh-token-cookie") == "true"
    _set_refresh_cookie(response, refresh_token)
    logger.info("oidc_login_success", user_id=str(user.id), issuer=issuer)
    return TokenResponse(
        access_token=access_token,
        refresh_token=None if use_cookie else refresh_token,
        expires_in=30 * 60,
    )


@router.post("/login", response_model=TokenResponse)
async def login(
    request: LoginRequest,
    http_request: Request,
    response: Response,
    db: AsyncSession = Depends(get_db),
    user_repo: UserRepository = Depends(get_user_repo),
):
    user = await user_repo.get_by_email_or_username(request.username)
    if not user or not verify_password(request.password, user.hashed_password):
        logger.warning("login_failed", username=request.username)
        raise AuthenticationError("Invalid credentials")

    if not user.is_active:
        raise AuthenticationError("Account is disabled")

    # Transparently upgrade hashes created before the SHA-256 pre-hashing
    # change so the full password entropy is preserved from now on.
    if needs_rehash(request.password, user.hashed_password):
        user.hashed_password = get_password_hash(request.password)
        await db.flush()
        logger.info("password_hash_upgraded", user_id=str(user.id))

    roles = resolve_user_roles(user)
    scopes = get_scopes_for_roles(roles)

    access_token = create_access_token(
        data={
            "sub": str(user.id),
            "username": user.username,
            "email": user.email,
            "roles": roles,
            "scopes": scopes,
        }
    )
    refresh_token, _, _ = _issue_persisted_refresh_token(
        db,
        str(user.id),
        {
            "sub": str(user.id),
            "username": user.username,
            "email": user.email,
            "roles": roles,
            "scopes": scopes,
        },
    )

    user.last_login = datetime.now(UTC)
    await db.commit()

    logger.info("login_success", user_id=str(user.id))
    use_cookie = http_request.headers.get("x-refresh-token-cookie") == "true"
    _set_refresh_cookie(response, refresh_token)
    return TokenResponse(
        access_token=access_token,
        refresh_token=None if use_cookie else refresh_token,
        expires_in=30 * 60,
    )


@router.post("/refresh", response_model=TokenResponse)
async def refresh_token(
    request: RefreshRequest,
    http_request: Request,
    response: Response,
    db: AsyncSession = Depends(get_db),
    user_repo: UserRepository = Depends(get_user_repo),
):
    try:
        raw_refresh_token = request.refresh_token or http_request.cookies.get(REFRESH_COOKIE_NAME)
        if not raw_refresh_token:
            raise AuthenticationError("Refresh token required")
        token_data = decode_refresh_token(raw_refresh_token)
    except AuthenticationError:
        raise
    except HTTPException as exc:
        if exc.status_code == 401:
            raise AuthenticationError("Invalid refresh token") from exc
        raise

    if not token_data.jti or not token_data.family_id:
        raise AuthenticationError("Refresh token is not registered")
    token_repo = RefreshTokenRepository(db)
    stored_token = await token_repo.get_by_token_id(token_data.jti)
    if (
        not stored_token
        or stored_token.user_id != token_data.sub
        or stored_token.family_id != token_data.family_id
        or stored_token.revoked_at is not None
    ):
        raise AuthenticationError("Refresh token is invalid or revoked")

    user = await user_repo.get(UUID(token_data.sub))
    if not user:
        raise AuthenticationError("User not found")
    if not user.is_active:
        raise AuthenticationError("User account is disabled")

    roles = resolve_user_roles(user)
    scopes = get_scopes_for_roles(roles)

    access_token = create_access_token(
        data={
            "sub": token_data.sub,
            "username": user.username,
            "email": user.email,
            "roles": roles,
            "scopes": scopes,
        }
    )
    new_refresh_token, new_token_id, _ = _issue_persisted_refresh_token(
        db,
        token_data.sub,
        {
            "sub": token_data.sub,
            "username": user.username,
            "email": user.email,
            "roles": roles,
            "scopes": scopes,
        },
        family_id=token_data.family_id,
    )
    if not await token_repo.consume(token_data.jti, new_token_id):
        raise AuthenticationError("Refresh token has already been used")
    stored_token.replaced_by_token_id = new_token_id
    await db.flush()

    logger.info("token_refreshed", user_id=token_data.sub)
    use_cookie = (
        http_request.headers.get("x-refresh-token-cookie") == "true"
        or http_request.cookies.get(REFRESH_COOKIE_NAME) is not None
    )
    _set_refresh_cookie(response, new_refresh_token)
    return TokenResponse(
        access_token=access_token,
        refresh_token=None if use_cookie else new_refresh_token,
        expires_in=30 * 60,
    )


@router.post("/logout")
async def logout(
    http_request: Request,
    response: Response,
    request: RefreshRequest | None = None,
    db: AsyncSession = Depends(get_db),
):
    raw_token = (
        (request.refresh_token if request else None)
        or http_request.cookies.get(REFRESH_COOKIE_NAME)
    )
    if raw_token:
        try:
            token_data = decode_refresh_token(raw_token)
        except HTTPException as error:
            if error.status_code != 401:
                raise
            logger.warning("logout_refresh_token_invalid")
        else:
            if token_data.family_id:
                await RefreshTokenRepository(db).revoke_family(token_data.family_id)
                await db.flush()
    _set_refresh_cookie(response, "", clear=True)
    return {"status": "logged_out"}


@router.post("/register", response_model=TokenResponse)
async def register(
    request: RegisterRequest,
    http_request: Request,
    response: Response,
    db: AsyncSession = Depends(get_db),
    user_repo: UserRepository = Depends(get_user_repo),
):
    from app.core.config import get_settings

    settings = get_settings()

    if settings.is_production:
        if not getattr(settings, "ALLOW_OPEN_REGISTRATION", False):
            all_users = await user_repo.list(skip=0, limit=1)
            if len(all_users) > 0:
                raise HTTPException(
                    status_code=403,
                    detail="Registration is disabled in production. Contact your administrator for an invitation.",
                )

    validate_password_strength(request.password, request.username, request.email)

    if await user_repo.get_by_email(request.email):
        raise HTTPException(status_code=400, detail="Email already registered")

    if await user_repo.get_by_username(request.username):
        raise HTTPException(status_code=400, detail="Username already taken")

    # A newly registered account must carry a role. Without one the issued
    # token had an empty scope list and every protected endpoint answered
    # 403, so the user could sign in but not use the console.
    #
    # The very first account in a fresh installation becomes an admin;
    # every later account gets the read-only "viewer" role. An admin can
    # promote the account from the Settings page.
    role_repo = RoleRepository(db)
    is_first_user = await user_repo.count() == 0
    default_role_name = "admin" if is_first_user else "viewer"
    default_role = await role_repo.get_by_name(default_role_name)
    if default_role is None:
        default_role = Role(name=default_role_name, description=f"Auto-assigned {default_role_name} role")
        db.add(default_role)
        await db.flush()

    hashed_password = get_password_hash(request.password)
    user = User(
        email=request.email,
        username=request.username,
        hashed_password=hashed_password,
        full_name=request.full_name,
        roles=[default_role],
    )
    user = await user_repo.create(user)

    # The roles are resolved *before* the commit: after `commit()` the
    # instance is expired and reading `user.roles` triggers a lazy load
    # outside the async context, which raises MissingGreenlet and turns the
    # registration into a 500.
    roles = resolve_user_roles(user)
    scopes = get_scopes_for_roles(roles)

    access_token = create_access_token(
        data={
            "sub": str(user.id),
            "username": user.username,
            "email": user.email,
            "roles": roles,
            "scopes": scopes,
        }
    )
    refresh_token, _, _ = _issue_persisted_refresh_token(
        db,
        str(user.id),
        {
            "sub": str(user.id),
            "username": user.username,
            "email": user.email,
            "roles": roles,
            "scopes": scopes,
        },
    )
    await db.commit()

    use_cookie = http_request.headers.get("x-refresh-token-cookie") == "true"
    _set_refresh_cookie(response, refresh_token)
    return TokenResponse(
        access_token=access_token,
        refresh_token=None if use_cookie else refresh_token,
        expires_in=30 * 60,
    )


@router.get("/me")
async def get_current_user_info(current_user: TokenData = Depends(get_current_active_user)):
    return {
        "id": current_user.sub,
        "username": current_user.username,
        "email": current_user.email,
        "roles": current_user.roles,
        "scopes": current_user.scopes,
    }

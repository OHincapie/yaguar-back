import hashlib
import hmac
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Annotated

import jwt
from fastapi import Depends
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlmodel import select
from sqlmodel.ext.asyncio.session import AsyncSession

from src.shared.database import get_session
from src.shared.middleware.errors import ForbiddenError, UnauthorizedError
from src.shared.settings import settings

bearer = HTTPBearer()

OWNER_ROLES = ("owner", "admin")


@dataclass
class AuthContext:
    user_id: str
    company_id: str
    # role/modules are looked up fresh from the DB on every request (not
    # embedded in the JWT) so revoking a user's access to a module takes
    # effect immediately, not on their next login/company-switch like the
    # JWT's user_id/company_id claims do. Costs one query per request.
    role: str = "member"
    modules: list[str] = field(default_factory=list)
    # Platform superadmin (operator of Yaguar), not a company role — gates
    # the cross-company chat audit endpoints. See User.is_superadmin.
    is_superadmin: bool = False

    def has_module(self, module: str) -> bool:
        return self.role in OWNER_ROLES or module in self.modules


def _password_stamp(password_hash: str) -> str:
    """Short fingerprint of the current password hash, carried in the token.
    Changing the password changes it, which ends every session opened with the
    old one. Keyed with the JWT secret so the token reveals nothing usable."""
    return hmac.new(settings.jwt_secret.encode(), password_hash.encode(), hashlib.sha256).hexdigest()[:16]


def create_access_token(user_id: str, company_id: str, password_hash: str) -> str:
    expire = datetime.now(timezone.utc) + timedelta(minutes=settings.jwt_expire_minutes)
    return jwt.encode(
        {"sub": user_id, "cid": company_id, "exp": expire, "pwd": _password_stamp(password_hash)},
        settings.jwt_secret,
        algorithm=settings.jwt_algorithm,
    )


async def get_current_user(
    credentials: Annotated[HTTPAuthorizationCredentials, Depends(bearer)],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> AuthContext:
    try:
        payload = jwt.decode(
            credentials.credentials,
            settings.jwt_secret,
            algorithms=[settings.jwt_algorithm],
        )
    except jwt.InvalidTokenError:
        raise UnauthorizedError("Invalid token")

    user_id = payload.get("sub")
    company_id = payload.get("cid")
    if not user_id or not company_id:
        raise UnauthorizedError("Invalid token")

    # Import here, not at module load, to avoid a circular import with
    # src.domains.accounts.service (which imports create_access_token from
    # this module).
    from src.domains.accounts.models import User, UserCompany

    # Membership and user come in one query — this runs on every request, so a
    # second round trip here is paid by the whole app. Both are read fresh so
    # that removing someone, deactivating them or revoking superadmin takes
    # effect immediately, not on their next login.
    result = await session.exec(  # type: ignore
        select(UserCompany, User)
        .join(User, User.id == UserCompany.user_id)  # type: ignore[arg-type]
        .where(UserCompany.user_id == user_id, UserCompany.company_id == company_id)
    )
    row = result.first()
    if row is None:
        raise UnauthorizedError("Ya no perteneces a esta empresa")
    membership, user = row
    if not user.is_active:
        raise UnauthorizedError("Esta cuenta está desactivada")

    # Tokens issued before this claim existed don't carry it; they stay valid
    # until they expire (30 days) rather than logging everyone out.
    stamp = payload.get("pwd")
    if stamp is not None and not hmac.compare_digest(str(stamp), _password_stamp(user.password_hash)):
        raise UnauthorizedError("La contraseña cambió, vuelve a iniciar sesión")

    return AuthContext(
        user_id=user_id,
        company_id=company_id,
        role=membership.role.value if hasattr(membership.role, "value") else str(membership.role),
        modules=membership.modules,
        is_superadmin=bool(user.is_superadmin),
    )


CurrentUser = Annotated[AuthContext, Depends(get_current_user)]


def require_module(module: str):
    """Use as a router-level dependency: gates every route in that router
    behind the given module key unless the caller is owner/admin (who
    always have full access, by design — see AuthContext.has_module)."""

    async def check(current_user: CurrentUser) -> None:
        if not current_user.has_module(module):
            raise ForbiddenError(f"Tu cuenta no tiene acceso al módulo '{module}'")

    return check


async def require_owner_or_admin(current_user: CurrentUser) -> None:
    """For account-level actions (managing users) that aren't tied to a
    business module — only owner/admin, regardless of any module grant."""
    if current_user.role not in OWNER_ROLES:
        raise ForbiddenError("Solo un dueño o administrador puede hacer esto")


async def require_superadmin(current_user: CurrentUser) -> None:
    """Platform-operator-only actions that cross the company boundary (the
    chat audit endpoints). Not a company role — see User.is_superadmin."""
    if not current_user.is_superadmin:
        raise ForbiddenError("Superadmin only")

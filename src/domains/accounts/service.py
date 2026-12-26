import re

import bcrypt

from src.domains.accounts.models import MODULE_KEYS, Company, CompanyRole, User, UserCompany
from src.domains.accounts.repository import AccountsRepository
from src.domains.accounts.schemas import (
    ChangePasswordRequest,
    CompanyUserCreate,
    CompanyUserUpdate,
    LoginRequest,
    RegisterRequest,
)
from src.shared.middleware.auth import OWNER_ROLES, create_access_token
from src.shared.middleware.errors import (
    BusinessError,
    ConflictError,
    ForbiddenError,
    NotFoundError,
    UnauthorizedError,
)

_BAD_CREDENTIALS = "Correo o contraseña incorrectos"


def _slugify(name: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")
    return slug or "empresa"


def _hash_password(password: str) -> str:
    return bcrypt.hashpw(password.encode(), bcrypt.gensalt()).decode()


def _password_matches(password: str, password_hash: str) -> bool:
    # bcrypt ignores everything past byte 72 and recent versions raise instead
    # of ignoring it; cutting here keeps a long input a plain "incorrect".
    return bcrypt.checkpw(password.encode()[:72], password_hash.encode())


class AccountsService:
    def __init__(self, repo: AccountsRepository):
        self.repo = repo

    async def register(self, data: RegisterRequest) -> tuple[str, User, Company]:
        existing = await self.repo.get_user_by_email(data.email)
        if existing:
            raise ConflictError(f"Ya existe una cuenta con el correo '{data.email}'")

        base_slug = _slugify(data.company_name)
        slug = base_slug
        suffix = 1
        while await self.repo.slug_exists(slug):
            suffix += 1
            slug = f"{base_slug}-{suffix}"

        # One transaction: failing halfway used to leave a user with no company,
        # unable to log in and unable to register again with that email.
        user = await self.repo.create_user(
            User(email=data.email.lower(), password_hash=_hash_password(data.password), name=data.name), commit=False
        )
        company = await self.repo.create_company(Company(name=data.company_name, slug=slug), commit=False)
        await self.repo.add_membership(
            UserCompany(user_id=user.id, company_id=company.id, role=CompanyRole.OWNER), commit=False
        )

        # Import here, not at module load, to avoid sales <-> accounts
        # circular imports (SaleService already depends on AccountsRepository).
        from src.domains.expenses.repository import ExpenseAccountRepository
        from src.domains.sales.repository import PaymentMethodRepository

        await PaymentMethodRepository(self.repo.session).seed_defaults(company.id, commit=False)
        await ExpenseAccountRepository(self.repo.session).seed_defaults(company.id, commit=False)
        await self.repo.commit()

        token = create_access_token(user_id=user.id, company_id=company.id, password_hash=user.password_hash)
        return token, user, company

    async def login(self, data: LoginRequest) -> tuple[str, User, Company]:
        user = await self.repo.get_user_by_email(data.email)
        if not user or not user.is_active:
            raise UnauthorizedError(_BAD_CREDENTIALS)
        if not _password_matches(data.password, user.password_hash):
            raise UnauthorizedError(_BAD_CREDENTIALS)

        memberships = await self.repo.list_memberships(user.id)
        if not memberships:
            raise UnauthorizedError("Tu usuario no tiene acceso a ninguna empresa")

        company = await self.repo.get_company(memberships[0].company_id)
        assert company is not None
        token = create_access_token(user_id=user.id, company_id=company.id, password_hash=user.password_hash)
        return token, user, company

    async def switch_company(self, user_id: str, company_id: str) -> tuple[str, Company]:
        membership = await self.repo.get_membership(user_id, company_id)
        if not membership:
            raise NotFoundError("Company", company_id)
        company = await self.repo.get_company(company_id)
        user = await self.repo.get_user(user_id)
        assert company is not None and user is not None
        token = create_access_token(user_id=user_id, company_id=company_id, password_hash=user.password_hash)
        return token, company

    async def list_companies(self, user_id: str) -> list[tuple[Company, CompanyRole]]:
        return await self.repo.list_companies_with_role(user_id)

    async def get_me(self, user_id: str, company_id: str):
        profile = await self.repo.get_profile(user_id, company_id)
        if profile is None:
            raise NotFoundError("User", user_id)
        return profile

    async def get_settings(self, company_id: str) -> Company:
        company = await self.repo.get_company(company_id)
        if not company:
            raise NotFoundError("Company", company_id)
        return company

    async def update_settings(self, company_id: str, data: dict) -> Company:
        company = await self.repo.get_company(company_id)
        if not company:
            raise NotFoundError("Company", company_id)
        if "business_context" in data and data["business_context"] and len(data["business_context"]) > 1500:
            raise BusinessError("El contexto del negocio no puede superar 1500 caracteres")
        for field, value in data.items():
            setattr(company, field, value)
        return await self.repo.update_company(company)

    async def list_company_users(self, company_id: str) -> list[tuple[UserCompany, User]]:
        return await self.repo.list_company_members(company_id)

    async def create_company_user(
        self, company_id: str, data: CompanyUserCreate, *, actor_role: str
    ) -> tuple[UserCompany, User]:
        self._validate_modules(data.modules)
        self._ensure_can_touch_owner(actor_role, data.role)

        user = await self.repo.get_user_by_email(data.email)
        if user:
            if await self.repo.get_membership(user.id, company_id):
                raise ConflictError(f"'{data.email}' ya hace parte de esta empresa")
        else:
            # The admin chose this password, not the user — force them to
            # pick their own on first login.
            user = await self.repo.create_user(
                User(
                    email=data.email.lower(),
                    password_hash=_hash_password(data.password),
                    name=data.name,
                    must_change_password=True,
                ),
                commit=False,
            )

        membership = await self.repo.add_membership(
            UserCompany(user_id=user.id, company_id=company_id, role=data.role, modules=data.modules)
        )
        return membership, user

    async def update_company_user(
        self, company_id: str, user_id: str, data: CompanyUserUpdate, *, actor_role: str
    ) -> tuple[UserCompany, User]:
        """Role and modules belong to the membership in *this* company. Name,
        password and active state belong to the person, who may also work for
        other companies: changing those from here is only allowed when this is
        their only company. Otherwise anyone could add a stranger's email to
        their own company, reset that password and walk into the stranger's
        business with it."""
        membership = await self.repo.get_membership(user_id, company_id)
        user = await self.repo.get_user(user_id)
        if not membership or not user:
            raise NotFoundError("User", user_id)

        new_role = data.role if data.role is not None else membership.role
        self._ensure_can_touch_owner(actor_role, membership.role, new_role)
        if data.modules is not None:
            self._validate_modules(data.modules)

        changes_name = data.name is not None and data.name != user.name
        changes_active = data.is_active is not None and data.is_active != user.is_active
        if changes_name or changes_active or data.password is not None:
            if user.is_superadmin or len(await self.repo.list_memberships(user_id)) > 1:
                raise BusinessError(
                    f"{user.name} también trabaja en otra empresa, así que desde aquí solo puedes cambiar su rol "
                    "y sus módulos. Para quitarle el acceso, elimínalo del equipo; su contraseña la cambia "
                    "esa persona desde su propia sesión."
                )

        loses_control = membership.role in OWNER_ROLES and new_role not in OWNER_ROLES
        if loses_control or (changes_active and not data.is_active and membership.role in OWNER_ROLES):
            await self._ensure_not_last_owner(company_id, user_id)

        membership.role = new_role
        if data.modules is not None:
            membership.modules = data.modules
        if data.name is not None:
            user.name = data.name
        if data.is_active is not None:
            user.is_active = data.is_active
        if data.password is not None:
            user.password_hash = _hash_password(data.password)
            # Same reasoning as account creation — the admin chose this
            # password, so force a change on the user's next login.
            user.must_change_password = True

        await self.repo.create_user(user, commit=False)
        await self.repo.update_membership(membership)  # commits both rows together
        return membership, user

    async def change_password(self, user_id: str, company_id: str, data: ChangePasswordRequest) -> str:
        """Self-service — the logged-in user changes their own password.
        Requires the current one even though they're already authenticated
        via JWT: a captured/leaked session token shouldn't be enough on its
        own to lock the real owner out by silently rotating the password.
        Clears must_change_password regardless of whether it was set —
        this also serves as a normal "change my password" action, not just
        the forced-after-admin-reset flow. Returns a new token, because the
        change invalidates every token issued with the previous password."""
        user = await self.repo.get_user(user_id)
        if not user:
            raise NotFoundError("User", user_id)
        if not _password_matches(data.current_password, user.password_hash):
            # Not a 401: that means "your session is over" to the frontend,
            # which would log the person out for a typo.
            raise BusinessError("La contraseña actual no es correcta")
        user.password_hash = _hash_password(data.new_password)
        user.must_change_password = False
        user = await self.repo.create_user(user)
        return create_access_token(user_id=user.id, company_id=company_id, password_hash=user.password_hash)

    async def remove_company_user(self, company_id: str, user_id: str, *, actor_role: str) -> None:
        membership = await self.repo.get_membership(user_id, company_id)
        if not membership:
            raise NotFoundError("User", user_id)
        self._ensure_can_touch_owner(actor_role, membership.role)
        if membership.role in OWNER_ROLES:
            await self._ensure_not_last_owner(company_id, user_id)
        await self.repo.remove_membership(membership)

    def _ensure_can_touch_owner(self, actor_role: str, *roles: CompanyRole) -> None:
        """Admins run the company day to day but can't create, change or remove
        an owner — otherwise an admin could take the business over."""
        if actor_role != CompanyRole.OWNER and CompanyRole.OWNER in roles:
            raise ForbiddenError("Solo un dueño puede hacer cambios sobre otro dueño")

    def _validate_modules(self, modules: list[str]) -> None:
        unknown = set(modules) - set(MODULE_KEYS)
        if unknown:
            raise BusinessError(f"Módulo desconocido: {', '.join(sorted(unknown))}")

    async def _ensure_not_last_owner(self, company_id: str, excluding_user_id: str) -> None:
        members = await self.repo.list_company_members(company_id)
        other_owners = [
            m
            for m, u in members
            if m.role in OWNER_ROLES and m.user_id != excluding_user_id and u.is_active
        ]
        if not other_owners:
            raise BusinessError("La empresa debe conservar al menos un dueño o administrador activo")

from sqlmodel import func, select
from sqlmodel.ext.asyncio.session import AsyncSession

from src.domains.accounts.models import Company, CompanyRole, User, UserCompany


class AccountsRepository:
    def __init__(self, session: AsyncSession):
        self.session = session

    async def get_user_by_email(self, email: str) -> User | None:
        """Case-insensitive: phone keyboards capitalize the first letter, and
        "Ana@x.com" is the same mailbox as "ana@x.com". An exact match wins if
        old data has both spellings."""
        result = await self.session.exec(  # type: ignore
            select(User).where(func.lower(User.email) == email.lower()).order_by((User.email == email).desc())
        )
        return result.first()

    async def get_user(self, user_id: str) -> User | None:
        result = await self.session.exec(select(User).where(User.id == user_id))  # type: ignore
        return result.first()

    async def get_company(self, company_id: str) -> Company | None:
        result = await self.session.exec(select(Company).where(Company.id == company_id))  # type: ignore
        return result.first()

    async def slug_exists(self, slug: str) -> bool:
        result = await self.session.exec(select(Company).where(Company.slug == slug))  # type: ignore
        return result.first() is not None

    async def commit(self) -> None:
        await self.session.commit()

    async def create_user(self, user: User, *, commit: bool = True) -> User:
        self.session.add(user)
        if commit:
            await self.session.commit()
            await self.session.refresh(user)
        else:
            await self.session.flush()
        return user

    async def create_company(self, company: Company, *, commit: bool = True) -> Company:
        self.session.add(company)
        if commit:
            await self.session.commit()
            await self.session.refresh(company)
        else:
            await self.session.flush()
        return company

    async def update_company(self, company: Company) -> Company:
        self.session.add(company)
        await self.session.commit()
        await self.session.refresh(company)
        return company

    async def add_membership(self, membership: UserCompany, *, commit: bool = True) -> UserCompany:
        self.session.add(membership)
        if commit:
            await self.session.commit()
        else:
            await self.session.flush()
        return membership

    async def get_profile(self, user_id: str, company_id: str) -> tuple[User, Company, UserCompany] | None:
        """User + company + membership in one round trip (GET /auth/me runs on
        every page load)."""
        result = await self.session.exec(  # type: ignore
            select(User, Company, UserCompany)
            .join(UserCompany, UserCompany.user_id == User.id)  # type: ignore[arg-type]
            .join(Company, Company.id == UserCompany.company_id)  # type: ignore[arg-type]
            .where(User.id == user_id, Company.id == company_id)
        )
        return result.first()

    async def list_companies_with_role(self, user_id: str) -> list[tuple[Company, CompanyRole]]:
        result = await self.session.exec(  # type: ignore
            select(Company, UserCompany.role)
            .join(UserCompany, UserCompany.company_id == Company.id)  # type: ignore[arg-type]
            .where(UserCompany.user_id == user_id)
            .order_by(UserCompany.created_at, Company.id)  # type: ignore[arg-type]
        )
        return result.all()

    async def get_membership(self, user_id: str, company_id: str) -> UserCompany | None:
        result = await self.session.exec(  # type: ignore
            select(UserCompany).where(
                UserCompany.user_id == user_id, UserCompany.company_id == company_id
            )
        )
        return result.first()

    async def list_memberships(self, user_id: str) -> list[UserCompany]:
        """Oldest first — login lands on the first one, so without an order a
        person invited to a second company could start landing there."""
        result = await self.session.exec(  # type: ignore
            select(UserCompany)
            .where(UserCompany.user_id == user_id)
            .order_by(UserCompany.created_at, UserCompany.company_id)  # type: ignore[arg-type]
        )
        return result.all()

    async def list_company_members(self, company_id: str) -> list[tuple[UserCompany, User]]:
        result = await self.session.exec(  # type: ignore
            select(UserCompany, User)
            .where(UserCompany.company_id == company_id, UserCompany.user_id == User.id)
            .order_by(User.name)
        )
        return result.all()

    async def update_membership(self, membership: UserCompany) -> UserCompany:
        self.session.add(membership)
        await self.session.commit()
        await self.session.refresh(membership)
        return membership

    async def remove_membership(self, membership: UserCompany) -> None:
        await self.session.delete(membership)
        await self.session.commit()

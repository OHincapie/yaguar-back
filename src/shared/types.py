from typing import Annotated, Generic, TypeVar

from pydantic import AfterValidator, BaseModel, Field

T = TypeVar("T")

# Request-side number types. Rejecting nonsense at the edge matters here: a
# negative quantity in a sale used to *add* stock, and NaN/Infinity would
# poison every sum it later takes part in.
PositiveQty = Annotated[float, Field(gt=0, le=1e9, allow_inf_nan=False)]
NonNegative = Annotated[float, Field(ge=0, le=1e13, allow_inf_nan=False)]
Finite = Annotated[float, Field(ge=-1e13, le=1e13, allow_inf_nan=False)]
Percentage = Annotated[float, Field(ge=0, le=100, allow_inf_nan=False)]


def _check_password(value: str) -> str:
    # bcrypt only looks at the first 72 bytes (and recent versions refuse
    # anything longer), so a longer password would fail or be silently cut.
    if len(value) < 8:
        raise ValueError("La contraseña debe tener al menos 8 caracteres")
    if len(value.encode()) > 72:
        raise ValueError("La contraseña es demasiado larga (máximo 72 caracteres)")
    return value


# For passwords being *set*. Logging in doesn't validate this, so accounts
# created before the rule existed keep working.
NewPassword = Annotated[str, AfterValidator(_check_password)]


class PaginatedResponse(BaseModel, Generic[T]):
    data: list[T]
    total: int
    page: int
    page_size: int
    pages: int


class MessageResponse(BaseModel):
    message: str


def money(value: float) -> float:
    """Amounts are kept to the cent. Rounding once, where the amount is
    computed, is what keeps totals, payments and the ledger equal."""
    return round(value + 0.0, 2)


def pesos(value: float) -> str:
    """Amount as text, the way the app writes it: $1.234.567, and $99,50 when
    there are cents. Same rule as `money` in the frontend's lib/format.ts."""
    amount = money(value)
    text = f"{abs(amount):,.0f}" if amount == int(amount) else f"{abs(amount):,.2f}"
    return ("-" if amount < 0 else "") + "$" + text.translate(str.maketrans(",.", ".,"))

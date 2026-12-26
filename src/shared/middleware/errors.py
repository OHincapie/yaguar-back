from fastapi import FastAPI, Request
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse


class NotFoundError(Exception):
    def __init__(self, resource: str, id: str | int):
        self.resource = resource
        self.id = id


class ConflictError(Exception):
    def __init__(self, message: str):
        self.message = message


class BusinessError(Exception):
    def __init__(self, message: str):
        self.message = message


class UnauthorizedError(Exception):
    def __init__(self, message: str = "Unauthorized"):
        self.message = message


class ForbiddenError(Exception):
    """Authenticated, but not allowed to do this — distinct from
    UnauthorizedError (401, not authenticated at all)."""

    def __init__(self, message: str = "Forbidden"):
        self.message = message


_RESOURCE_NAMES = {
    "Sale": "la venta",
    "Purchase": "la compra",
    "Product": "el producto",
    "Category": "la categoría",
    "Customer": "el cliente",
    "Supplier": "el proveedor",
    "User": "el usuario",
    "Company": "la empresa",
    "InventoryLevel": "el inventario del producto",
    "PaymentMethod": "la forma de pago",
    "ExpenseAccount": "la cuenta de gasto",
    "Gasto": "el gasto",
    "AgentAlert": "la alerta",
    "Conversation": "la conversación",
}

_FIELD_NAMES = {
    "qty": "la cantidad",
    "unit_price": "el precio",
    "unit_cost": "el costo",
    "price": "el precio",
    "cost": "el costo",
    "amount": "el monto",
    "password": "la contraseña",
    "new_password": "la contraseña",
    "email": "el correo",
    "discount_pct": "el descuento",
    "tax_pct": "el impuesto",
    "credit_days": "los días de crédito",
    "lines": "los productos",
    "payments": "el pago",
}


def _describe_validation_error(error: dict) -> str:
    """One readable sentence for the first thing wrong with a request. The UI
    shows this text to the user, who can't do anything with FastAPI's default
    list of error objects."""
    message = str(error.get("msg", ""))
    if error.get("type") == "value_error":
        return message.removeprefix("Value error, ")
    names = [str(part) for part in error.get("loc", ()) if isinstance(part, str)]
    field = names[-1] if names else ""
    label = _FIELD_NAMES.get(field, f"'{field}'")
    ctx = error.get("ctx") or {}
    match error.get("type"):
        case "greater_than":
            detail = f"debe ser mayor que {ctx.get('gt')}"
        case "greater_than_equal":
            detail = f"no puede ser menor que {ctx.get('ge')}"
        case "less_than_equal":
            detail = f"no puede ser mayor que {ctx.get('le')}"
        case "missing":
            detail = "es obligatorio"
        case "too_short":
            detail = "no puede estar vacío"
        case _:
            detail = "no es válido"
    return f"Revisa {label}: {detail}"


def register_error_handlers(app: FastAPI) -> None:
    @app.exception_handler(RequestValidationError)
    async def validation_handler(request: Request, exc: RequestValidationError) -> JSONResponse:
        errors = exc.errors()
        # `errors` keeps the technical detail for whoever is debugging, minus
        # `input`, which would echo back what was sent (a password, say).
        return JSONResponse(
            status_code=422,
            content={
                "detail": _describe_validation_error(errors[0]) if errors else "Datos inválidos",
                "errors": jsonable_encoder([{"loc": e.get("loc"), "type": e.get("type")} for e in errors]),
            },
        )

    @app.exception_handler(NotFoundError)
    async def not_found_handler(request: Request, exc: NotFoundError) -> JSONResponse:
        return JSONResponse(
            status_code=404,
            content={"detail": f"No se encontró {_RESOURCE_NAMES.get(exc.resource, exc.resource)}"},
        )

    @app.exception_handler(ConflictError)
    async def conflict_handler(request: Request, exc: ConflictError) -> JSONResponse:
        return JSONResponse(status_code=409, content={"detail": exc.message})

    @app.exception_handler(BusinessError)
    async def business_handler(request: Request, exc: BusinessError) -> JSONResponse:
        return JSONResponse(status_code=422, content={"detail": exc.message})

    @app.exception_handler(UnauthorizedError)
    async def unauthorized_handler(request: Request, exc: UnauthorizedError) -> JSONResponse:
        return JSONResponse(status_code=401, content={"detail": exc.message})

    @app.exception_handler(ForbiddenError)
    async def forbidden_handler(request: Request, exc: ForbiddenError) -> JSONResponse:
        return JSONResponse(status_code=403, content={"detail": exc.message})

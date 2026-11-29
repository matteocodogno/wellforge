from django.http import HttpRequest
from ninja import Router, Schema

router = Router(tags=["products"])


class Product(Schema):
    sku: str
    name: str


@router.get("", response=list[Product])
def list_products(request: HttpRequest) -> list[Product]:
    return [Product(sku="A-1", name="Anvil")]

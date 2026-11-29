from ninja import NinjaAPI

from catalog.api import router as catalog_router

api = NinjaAPI(title="catalog")
api.add_router("/products", catalog_router)

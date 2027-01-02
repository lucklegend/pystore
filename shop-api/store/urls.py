from django.urls import path
from rest_framework.routers import DefaultRouter

from .payment_views import HitPayWebhookView, PayMongoWebhookView
from .views import (
    CategoryViewSet,
    CountryListView,
    DeliveryAddressViewSet,
    OrderViewSet,
    PaymentTermsView,
    ProductViewSet,
)

router = DefaultRouter()
router.register("categories", CategoryViewSet, basename="category")
router.register("products", ProductViewSet, basename="product")
router.register("orders", OrderViewSet, basename="order")
router.register("addresses", DeliveryAddressViewSet, basename="address")

urlpatterns = [
    path("countries/", CountryListView.as_view(), name="country-list"),
    path("payments/terms/", PaymentTermsView.as_view(), name="payment-terms"),
    path("payments/paymongo/webhook/", PayMongoWebhookView.as_view(), name="paymongo-webhook"),
    path("payments/hitpay/webhook/", HitPayWebhookView.as_view(), name="hitpay-webhook"),
    *router.urls,
]

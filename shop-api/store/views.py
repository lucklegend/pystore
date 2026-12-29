from django.db.models import ProtectedError, QuerySet
from django_countries import countries
from rest_framework import filters, mixins, permissions, status, viewsets
from rest_framework.decorators import action
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.throttling import BaseThrottle, ScopedRateThrottle
from rest_framework.views import APIView

from .addresses import create_address, delete_address, update_address
from .currency import SUPPORTED, currency_for_country
from .models import Category, DeliveryAddress, Order, Product
from .payments import (
    SHOPPER_CHECK_LIMITS,
    check_payment,
    get_gateway,
    minimum_order_total,
    payments_enabled,
    provider_for,
    start_payment,
)
from .permissions import IsStaffOrReadOnly
from .serializers import (
    CategorySerializer,
    DeliveryAddressSerializer,
    OrderCreateSerializer,
    OrderSerializer,
    ProductSerializer,
)
from .services import cancel_order, place_order


# The largest primary key a row can have: SQLite's INTEGER and a bigint column are both signed
# 64-bit. A bigger number in a query raises OverflowError on SQLite instead of matching nothing.
MAX_ID = 2**63 - 1


def parse_id(raw: str) -> int | None:
    """Return raw as an id if it is decimal digits naming a possible row, or None.

    isdecimal() rather than isdigit(): isdigit() also accepts characters such as "²" that int()
    rejects. int() also refuses strings past 4300 digits.
    """
    if not raw.isdecimal():
        return None
    try:
        value = int(raw)
    except ValueError:
        return None
    return value if value <= MAX_ID else None


def parse_id_list(raw: str) -> list[int]:
    ids = (parse_id(part.strip()) for part in raw.split(","))
    return [value for value in ids if value is not None]


class CategoryViewSet(viewsets.ModelViewSet):
    queryset = Category.objects.all()
    serializer_class = CategorySerializer
    permission_classes = [IsStaffOrReadOnly]
    pagination_class = None


class ProductViewSet(viewsets.ModelViewSet):
    """Products. Customers see active products only; staff see and manage everything.

    Query params: ?search=, ?category=<id>, ?ids=1,2,3, ?ordering=price|-price|name|-created_at
    """

    serializer_class = ProductSerializer
    permission_classes = [IsStaffOrReadOnly]
    filter_backends = [filters.SearchFilter, filters.OrderingFilter]
    search_fields = ["name", "description"]
    ordering_fields = ["price", "name", "created_at"]

    def get_queryset(self) -> QuerySet[Product]:
        queryset = Product.objects.select_related("category")
        if not self.request.user.is_staff:
            queryset = queryset.filter(is_active=True)

        category = self.request.query_params.get("category", "")
        if category.isdecimal():
            # A number too large to be an id names no category, like an unknown one.
            category_id = parse_id(category)
            queryset = queryset.filter(category_id=category_id) if category_id is not None else queryset.none()

        ids = self.request.query_params.get("ids")
        if ids is not None:
            queryset = queryset.filter(pk__in=parse_id_list(ids))
        return queryset

    def destroy(self, request: Request, *args, **kwargs) -> Response:
        try:
            return super().destroy(request, *args, **kwargs)
        except ProtectedError:
            return Response(
                {"detail": "This product appears in orders and can't be deleted. Mark it inactive instead."},
                status=status.HTTP_409_CONFLICT,
            )


class PaymentTermsView(APIView):
    """Whether payment is on, and the smallest order it allows, per currency.

    `currencies` maps each currency's code to {enabled, currency, minimum_total}. The same three keys at the
    top level are PHP's.
    """

    permission_classes = [permissions.AllowAny]

    def get(self, request: Request) -> Response:
        currencies = {currency.value: self.terms_in(currency) for currency in SUPPORTED}
        return Response({**self.terms_in(Order.Currency.PHP), "currencies": currencies})

    def terms_in(self, currency: Order.Currency) -> dict[str, bool | str | None]:
        minimum_total = minimum_order_total(currency)
        return {
            "enabled": payments_enabled(currency),
            "currency": currency.value,
            # A string, as prices are: JSON would otherwise carry the Decimal as a float.
            "minimum_total": None if minimum_total is None else f"{minimum_total:.2f}",
        }


class CountryListView(APIView):
    """ISO 3166-1 countries for the address forms, sorted by name: [{code, name, currency}, ...].

    `currency` is what an order shipped there is in while that currency is on in the payment terms. While it is
    off, the order is in PHP.
    """

    permission_classes = [permissions.AllowAny]

    def get(self, request: Request) -> Response:
        return Response(
            [
                {"code": country.code, "name": country.name, "currency": currency_for_country(country.code).value}
                for country in countries
            ]
        )


class DeliveryAddressViewSet(viewsets.ModelViewSet):
    """The caller's own delivery addresses, default first.

    Own-only for everyone, staff included, so another user's id is a 404 on every verb.
    """

    serializer_class = DeliveryAddressSerializer
    permission_classes = [permissions.IsAuthenticated]
    pagination_class = None
    # Per user, on writes only: shop-web lists the addresses on every cart view.
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = "addresses"

    def get_throttles(self) -> list[BaseThrottle]:
        if self.request.method in permissions.SAFE_METHODS:
            return []
        return super().get_throttles()

    def get_queryset(self) -> QuerySet[DeliveryAddress]:
        return DeliveryAddress.objects.filter(user=self.request.user)

    def perform_create(self, serializer: DeliveryAddressSerializer) -> None:
        serializer.instance = create_address(self.request.user, serializer.validated_data)

    def perform_update(self, serializer: DeliveryAddressSerializer) -> None:
        serializer.instance = update_address(serializer.instance, serializer.validated_data)

    def perform_destroy(self, instance: DeliveryAddress) -> None:
        delete_address(instance)


class OrderViewSet(
    mixins.CreateModelMixin,
    mixins.ListModelMixin,
    mixins.RetrieveModelMixin,
    viewsets.GenericViewSet,
):
    """Orders. Customers see their own; staff see all."""

    permission_classes = [permissions.IsAuthenticated]
    # Per user, on the payment/check action, which names ScopedRateThrottle itself. Pay and cancel have their own scopes.
    throttle_scope = "payments"

    def get_queryset(self) -> QuerySet[Order]:
        queryset = Order.objects.select_related("user").prefetch_related("items__product", "payments")
        if self.request.user.is_staff:
            return queryset
        return queryset.filter(user=self.request.user)

    def get_serializer_class(self):
        return OrderCreateSerializer if self.action == "create" else OrderSerializer

    def create(self, request: Request, *args, **kwargs) -> Response:
        serializer = OrderCreateSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        lines = [(line["product"], line["quantity"]) for line in serializer.validated_data["items"]]
        # While payment is on, an order too small to be paid online can't be placed.
        order = place_order(
            request.user,
            lines,
            serializer.validated_data.get("delivery_address"),
            minimum_total=minimum_order_total,
            sgd_enabled=payments_enabled(Order.Currency.SGD),
            expected_currency=serializer.validated_data.get("expected_currency"),
            expected_total=serializer.validated_data.get("expected_total"),
        )
        order = self.get_queryset().get(pk=order.pk)
        return Response(OrderSerializer(order).data, status=status.HTTP_201_CREATED)

    @action(detail=True, methods=["post"], throttle_classes=[ScopedRateThrottle], throttle_scope="cancel")
    def cancel(self, request: Request, pk: str | None = None) -> Response:
        """Cancel a pending order. Throttled, since a refused cancel can be repeated and each try may call HitPay."""
        order = self.get_object()
        order = cancel_order(order, get_gateway(provider_for(order.currency)))
        order = self.get_queryset().get(pk=order.pk)
        return Response(OrderSerializer(order).data)

    @action(detail=True, methods=["post"], throttle_classes=[ScopedRateThrottle], throttle_scope="pay")
    def pay(self, request: Request, pk: str | None = None) -> Response:
        """Start paying for the caller's own pending order: {"checkout_url"} to send the shopper to.

        Throttled lower than the check: presses sent together each make a session, and all but one are then closed.
        """
        order = self.get_object()
        checkout_url = start_payment(order, request.user, get_gateway(provider_for(order.currency)))
        return Response({"checkout_url": checkout_url}, status=status.HTTP_201_CREATED)

    @action(
        detail=True,
        methods=["post"],
        url_path="payment/check",
        url_name="payment-check",
        throttle_classes=[ScopedRateThrottle],
    )
    def payment_check(self, request: Request, pk: str | None = None) -> Response:
        """Ask the payment provider about the order's unpaid sessions, record the answers, and return the order."""
        order = self.get_object()
        provider = provider_for(order.currency)
        check_payment(order, get_gateway(provider), limit=SHOPPER_CHECK_LIMITS.get(provider))
        order = self.get_queryset().get(pk=order.pk)
        return Response(OrderSerializer(order).data)

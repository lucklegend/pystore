"""HTTP client for shop-api. Every shop read and write in this project goes through here."""
from __future__ import annotations

from typing import Any, Mapping

import requests

NON_FIELD_KEYS = ("detail", "non_field_errors", "items", "delivery_address")


def flatten_errors(data: Any, prefix: str = "") -> list[str]:
    """Turn a DRF error payload (str, list or nested dict) into readable lines."""
    if data is None:
        return []
    if isinstance(data, str):
        return [f"{prefix}{data}"]
    if isinstance(data, list):
        return [line for item in data for line in flatten_errors(item, prefix)]
    if isinstance(data, dict):
        return [
            line
            for key, value in data.items()
            for line in flatten_errors(value, "" if key in NON_FIELD_KEYS else f"{prefix}{key}: ")
        ]
    return [f"{prefix}{data}"]


class ApiError(Exception):
    def __init__(self, status: int, data: Any):
        self.status = status
        self.data = data
        super().__init__(self.message)

    @property
    def message(self) -> str:
        return " ".join(flatten_errors(self.data)) or f"Request failed ({self.status})."

    @property
    def code(self) -> str | None:
        """What shop-api calls this refusal, where it gives it a name."""
        return self.data.get("code") if isinstance(self.data, dict) else None

    @property
    def is_throttled(self) -> bool:
        return self.status == 429

    def field_errors(self) -> dict[str, list[str]]:
        if not isinstance(self.data, dict):
            return {}
        return {
            key: flatten_errors(value)
            for key, value in self.data.items()
            if key not in NON_FIELD_KEYS
        }

    def general_errors(self) -> list[str]:
        if not isinstance(self.data, dict):
            return flatten_errors(self.data)
        return [line for key in NON_FIELD_KEYS for line in flatten_errors(self.data.get(key))]


class ShopApi:
    def __init__(
        self,
        base_url: str,
        token: str | None = None,
        http: requests.Session | None = None,
        timeout: float = 5.0,
    ):
        self.base_url = base_url.rstrip("/")
        self.token = token
        self.http = http or requests.Session()
        self.timeout = timeout

    def _request(
        self,
        method: str,
        path: str,
        *,
        params: Mapping[str, Any] | None = None,
        json: Any = None,
        headers: Mapping[str, str] | None = None,
    ) -> Any:
        headers = {"Accept": "application/json", **(headers or {})}
        if self.token:
            headers["Authorization"] = f"Token {self.token}"
        try:
            response = self.http.request(
                method,
                f"{self.base_url}/{path.lstrip('/')}",
                params=params,
                json=json,
                headers=headers,
                timeout=self.timeout,
            )
        except requests.RequestException as exc:
            raise ApiError(503, {"detail": "The shop service is unavailable. Please try again shortly."}) from exc

        data: Any = None
        if response.content:
            try:
                data = response.json()
            except ValueError:
                data = {"detail": response.text[:200]}
        if response.status_code >= 400:
            raise ApiError(response.status_code, data)
        return data

    # Auth
    def login(self, username: str, password: str) -> dict:
        return self._request("POST", "auth/login/", json={"username": username, "password": password})

    def register(self, username: str, email: str, password: str, full_name: str) -> dict:
        return self._request(
            "POST",
            "auth/register/",
            json={"username": username, "email": email, "password": password, "full_name": full_name},
        )

    def logout(self) -> None:
        self._request("POST", "auth/logout/")

    def me(self) -> dict:
        return self._request("GET", "auth/me/")

    def update_me(self, full_name: str) -> dict:
        return self._request("PATCH", "auth/me/", json={"full_name": full_name})

    def create_handoff(self, state: str) -> dict:
        return self._request("POST", "auth/handoff/", json={"state": state})

    def redeem_handoff(self, code: str, state: str, client_secret: str) -> dict:
        return self._request(
            "POST",
            "auth/handoff/redeem/",
            json={"code": code, "state": state},
            headers={"X-SSO-Client-Secret": client_secret},
        )

    # CMS
    def get_cms_page(self, path: str) -> dict:
        return self._request("GET", "cms/pages/resolve/", params={"path": path})

    def get_cms_navigation(self) -> dict:
        return self._request("GET", "cms/navigation/")

    # Catalogue
    def list_categories(self) -> list[dict]:
        return self._request("GET", "categories/")

    def list_products(self, params: Mapping[str, Any] | None = None) -> dict:
        return self._request("GET", "products/", params=params)

    def get_product(self, product_id: int) -> dict:
        return self._request("GET", f"products/{product_id}/")

    def create_product(self, payload: dict) -> dict:
        return self._request("POST", "products/", json=payload)

    def update_product(self, product_id: int, payload: dict) -> dict:
        return self._request("PUT", f"products/{product_id}/", json=payload)

    def delete_product(self, product_id: int) -> None:
        self._request("DELETE", f"products/{product_id}/")

    # Countries and delivery addresses
    def list_countries(self) -> list[dict]:
        return self._request("GET", "countries/")

    def list_addresses(self) -> list[dict]:
        return self._request("GET", "addresses/")

    def get_address(self, address_id: int) -> dict:
        return self._request("GET", f"addresses/{address_id}/")

    def create_address(self, payload: dict) -> dict:
        return self._request("POST", "addresses/", json=payload)

    def update_address(self, address_id: int, payload: dict) -> dict:
        return self._request("PUT", f"addresses/{address_id}/", json=payload)

    def set_default_address(self, address_id: int) -> dict:
        return self._request("PATCH", f"addresses/{address_id}/", json={"is_default": True})

    def delete_address(self, address_id: int) -> None:
        self._request("DELETE", f"addresses/{address_id}/")

    # Orders
    def list_orders(self, page: int = 1) -> dict:
        return self._request("GET", "orders/", params={"page": page})

    def get_order(self, order_id: int) -> dict:
        return self._request("GET", f"orders/{order_id}/")

    def create_order(
        self,
        lines: Mapping[int, int],
        address_id: int,
        *,
        expected_currency: str | None = None,
        expected_total: str | None = None,
    ) -> dict:
        """Place the order. A 400 with the code total_changed means it no longer matches what was expected."""
        items = [{"product": product_id, "quantity": quantity} for product_id, quantity in lines.items()]
        payload = {"items": items, "delivery_address": address_id}
        if expected_currency is not None:
            payload["expected_currency"] = expected_currency
        if expected_total is not None:
            payload["expected_total"] = expected_total
        return self._request("POST", "orders/", json=payload)

    def cancel_order(self, order_id: int) -> dict:
        return self._request("POST", f"orders/{order_id}/cancel/")

    def start_payment(self, order_id: int) -> dict:
        """Ask shop-api for a PayMongo checkout page for the order: {"checkout_url": "https://..."}."""
        return self._request("POST", f"orders/{order_id}/pay/")

    def payment_terms(self) -> dict:
        """Whether payment is on, and its minimum: {"enabled": bool, "currency": "PHP", "minimum_total": "20.00" | None}."""
        return self._request("GET", "payments/terms/")

    def check_payment(self, order_id: int) -> dict:
        """Have shop-api ask PayMongo whether the order is paid. Returns the order, as get_order does."""
        return self._request("POST", f"orders/{order_id}/payment/check/")

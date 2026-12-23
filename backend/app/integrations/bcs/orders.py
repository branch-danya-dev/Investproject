"""BCS Trade API. Used only in the opt-in worker. Writes have no retry path."""
from dataclasses import dataclass
from decimal import Decimal
import json
from uuid import UUID

from app.integrations.bcs.client import BcsReadOnly, BrokerError, _object

ORDERS = "/trade-api-bff-operations/api/v1/orders"
SEARCH = "/trade-api-bff-order-details/api/v1/orders/search"
STATES = {"0": "open", "1": "partial", "2": "filled", "4": "cancelled",
          "6": "cancelling", "8": "rejected", "10": "accepted"}
FINAL = {"filled", "cancelled", "rejected"}
CANCELLABLE = {"open", "partial", "accepted"}


def require(condition):
    if not condition:
        raise BrokerError("order_mismatch")


def valid_id(value):
    try:
        return isinstance(value, str) and str(UUID(value)) == value and UUID(value).version == 4
    except ValueError:
        return False


@dataclass(frozen=True)
class LimitBuy:
    client_id: str
    ticker: str
    board: str
    quantity: int
    price: Decimal

    def __post_init__(self):
        BcsReadOnly._market_identity(self.ticker, self.board)
        require(valid_id(self.client_id) and type(self.quantity) is int and 0 < self.quantity <= 2147483647)
        require(isinstance(self.price, Decimal) and self.price.is_finite() and 0 < self.price < 10000
                and self.price.normalize().as_tuple().exponent >= -8)

    def body(self):
        # The wire type is JSON number. Never round through a binary float.
        fields = dict(clientOrderId=self.client_id, side="1", orderType="2", timeInForce="1",
                      orderQuantity=self.quantity, ticker=self.ticker, classCode=self.board)
        return (json.dumps(fields)[:-1] + ', "price":' + format(self.price, 'f') + '}').encode("ascii")


def quantity(value):
    require(type(value) in (int, Decimal) and 0 <= value <= 2147483647 and int(value) == value)
    return int(value)


def report(payload, buy, *, cancel_id=None, lookup=False):
    """Only one unambiguous cumulative report may change the durable state."""
    original, client = payload.get("originalClientOrderId"), payload.get("clientOrderId")
    require(isinstance(client, str) and (original is None or original == buy.client_id))
    if lookup:
        require(original == buy.client_id or client == buy.client_id)
    else:
        require(client == (cancel_id or buy.client_id))
    rows = payload.get("data")
    require(isinstance(rows, list) and len(rows) == 1 and isinstance(rows[0], dict))
    row = rows[0]
    state = row.get("orderStatus")
    require(isinstance(state, str) and state in STATES)
    require((row.get("ticker"), row.get("classCode"), row.get("side"), row.get("orderType")) ==
            (buy.ticker, buy.board, "1", "2"))
    require(quantity(row.get("orderQuantity")) == buy.quantity and
            type(row.get("price")) in (int, Decimal) and row["price"] == buy.price)
    if row.get("timeInForce") is not None:
        require(quantity(row["timeInForce"]) == 1)
    filled = quantity(row.get("executedQuantity"))
    require(filled <= buy.quantity)
    if state in ("0", "10", "8"):
        require(filled == 0)
    if state == "1":
        require(0 < filled < buy.quantity)
    require((state == "2") == (filled == buy.quantity))
    if row.get("remainedQuantity") is not None:
        remaining = quantity(row["remainedQuantity"])
        require(remaining == buy.quantity - filled or (state in ("4", "8") and remaining == 0))
    average = row.get("averagePrice") if filled else None
    if average is not None:
        require(type(average) in (int, Decimal) and 0 < average <= buy.price)
    return STATES[state], filled, None if average is None else str(average)


class BcsTrading(BcsReadOnly):
    _client_id = "trade-api-write"

    def _once(self, method, path, **kwargs):
        # The caller binds the access token to the account before crossing the send boundary.
        # Neither token refresh nor a second attempt is allowed here, even for 401/429.
        if not self._access or self._clock() >= self._expires:
            raise BrokerError("authorization_expired")
        response = self._send(method, path, headers={"Authorization": "Bearer " + self._access,
                              "Accept": "application/json", "Content-Type": "application/json"}, **kwargs)
        self._check(response)
        return _object(response)

    def require_empty_book_of_orders(self):
        # No date filter. Any other active or partially filled order blocks a new buy.
        result = self._once("POST", SEARCH, params={"page": 0, "size": 1}, json={"orderStatus": [3]})
        if (result.get("records") != [] or type(result.get("totalRecords")) is not int
                or result["totalRecords"] != 0 or result.get("totalPages") not in (0, 1)):
            raise BrokerError("active_orders")

    def buy(self, order: LimitBuy):
        return report(self._once("POST", ORDERS + "/sync", content=order.body()), order)

    def cancel(self, order: LimitBuy, cancel_id: str):
        require(valid_id(cancel_id) and cancel_id != order.client_id)
        payload = self._once("POST", ORDERS + "/cancel/sync",
                             json=dict(orderIdType="1", orderId=order.client_id, clientOrderId=cancel_id))
        result = report(payload, order, cancel_id=cancel_id)
        # Rejection of a cancellation is not rejection of the original order.
        require(result[0] in ("cancelling", "cancelled", "filled"))
        return result

    def status(self, order: LimitBuy):
        payload = self._once("GET", ORDERS, params=dict(orderIdType="1", orderId=order.client_id))
        return report(payload, order, lookup=True)

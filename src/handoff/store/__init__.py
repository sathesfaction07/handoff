"""The customer's systems of record, as the agent finds them: an accounts service and an
orders service behind one HTTP API, with per-client tokens and an audit log.

These are mocks, but they behave like the real thing in the ways that matter to an agent:
they need a conversation id on every call, they refuse scopes a client was not granted,
they deduplicate writes by idempotency key, and they can be told to fail or slow down.
"""

from handoff.store.api import create_app
from handoff.store.state import Account, Order, Store

__all__ = ["Account", "Order", "Store", "create_app"]

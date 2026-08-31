"""The HTTP surface: FastAPI app factory, auth, and route modules.

Everything in this package is a thin translation layer — it never contains
queue/business logic itself, only calls into `queue/`, `db/`, and
`storage/` and shapes the result into a response. Keeping that boundary
strict is what makes `queue/client.py` (and its tests) usable from the CLI,
the housekeeper services, and this API without duplication.
"""

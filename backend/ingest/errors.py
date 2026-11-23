class IngestError(Exception):
    """An ingestion failure that maps to an HTTP status and a Spanish `detail` message."""

    status = 400

    def __init__(self, detail: str, status: int | None = None):
        super().__init__(detail)
        self.detail = detail
        if status is not None:
            self.status = status


class BadRequest(IngestError):
    status = 400


class Unauthorized(IngestError):
    status = 401


class NotFound(IngestError):
    status = 404


class PayloadTooLarge(IngestError):
    status = 413


class RateLimited(IngestError):
    """429 with the headers Sentry SDKs honour to back off (`Retry-After`, `X-Sentry-Rate-Limits`)."""

    status = 429

    def __init__(self, retry_after: int):
        super().__init__("El proyecto superó su límite de eventos por minuto.")
        self.retry_after = retry_after

    @property
    def headers(self) -> dict[str, str]:
        # <seconds>:<categories>:<scope>:<reason>; only errors are limited, transactions/sessions are ignored anyway.
        return {
            "Retry-After": str(self.retry_after),
            "X-Sentry-Rate-Limits": f"{self.retry_after}:error;default;security:project:rate_limited",
        }

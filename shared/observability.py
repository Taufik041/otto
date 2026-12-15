"""Error reporting to Sentry, shared by the gateway and the brain worker.

Off unless SENTRY_DSN is set, so tests, local runs and forks send nothing. When on, every event
carries the deployed commit (OTTO_VERSION, the same one GET /health reports) as its release, the
environment (OTTO_ENV), and which process sent it (component: gateway or worker).

Unhandled errors are reported by the SDK's integrations (FastAPI/Starlette for requests, asyncio
for tasks). The services also catch errors on purpose and carry on (a failed session, a daily job
that will try again tomorrow): those call report(e), so they still show up.
"""
import os
from contextlib import suppress

import sentry_sdk


def init_sentry(component: str, env=os.environ) -> bool:
    """Start Sentry for this process if SENTRY_DSN is set; True if it did."""
    dsn = (env.get("SENTRY_DSN") or "").strip()
    if not dsn:
        return False
    version = (env.get("OTTO_VERSION") or "").strip()
    sentry_sdk.init(
        dsn=dsn,
        release=f"otto@{version}" if version else None,
        environment=(env.get("OTTO_ENV") or "development").strip().lower(),
        # no user emails, IP addresses, cookies or Authorization headers leave the server
        send_default_pii=False,
        # performance tracing costs quota on the free plan: off unless asked for
        traces_sample_rate=float(env.get("SENTRY_TRACES_SAMPLE_RATE") or 0.0),
    )
    sentry_sdk.set_tag("component", component)
    return True


def report(exc: BaseException) -> None:
    """Send an error the caller caught and is carrying on from. Never raises."""
    with suppress(Exception):
        sentry_sdk.capture_exception(exc)

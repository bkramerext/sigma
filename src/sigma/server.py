"""Consistent dotenv-aware entrypoint for a separately launched backend."""

import logging
from copy import copy

from fastapi import FastAPI

from sigma.build_info import build_commit
from sigma.local_config import load_local_config


class _BuildAccessFormatter(logging.Formatter):
    def __init__(self, original: logging.Formatter, sha: str) -> None:
        super().__init__()
        self.original = original
        self.sha = sha

    def format(self, record: logging.LogRecord) -> str:
        if isinstance(record.args, tuple) and len(record.args) == 5:
            labeled = copy(record)
            client, method, target, version, status = record.args
            # Redact even early denials before a callback handler runs. Uvicorn
            # logs the request target supplied by the protocol implementation.
            if isinstance(target, str):
                path = target.split("?", 1)[0]
                if path.rstrip("/") == "/api/cloud-auth/callback" or path.startswith(
                    "/api/ai/auth/callback/"
                ):
                    target = path
            labeled.args = (f"{client} {self.sha}", method, target, version, status)
            return self.original.format(labeled)
        return self.original.format(record)


def _build_sha() -> str:
    """Keep access-log tags aligned with the session's process-pinned build."""
    return build_commit()[:7]


def _label_access_log() -> None:
    sha = _build_sha()
    for handler in logging.getLogger("uvicorn.access").handlers:
        formatter = handler.formatter
        if formatter is not None and not isinstance(formatter, _BuildAccessFormatter):
            handler.setFormatter(_BuildAccessFormatter(formatter, sha))


def _report_configuration_issues() -> None:
    """Log missing operator settings without revealing account identities."""
    import os

    from sigma import cloud_auth, cloud_sponsor

    cfg = cloud_auth.config()
    if not cfg.enabled:
        return
    log = logging.getLogger("sigma.configuration")
    if cfg.error:
        log.error(
            "SIGMA cloud authentication configuration: %s. Check "
            "SIGMA_CLOUD_PUBLIC_ORIGIN, SIGMA_CLOUD_AUTH_HOME and, "
            "in hosted mode, GOOGLE_OIDC_CLIENT_ID, GOOGLE_OIDC_CLIENT_SECRET(_FILE), "
            "and SIGMA_CLOUD_ADMIN_CONTACT_EMAIL.",
            cfg.error,
        )
    if (
        cloud_sponsor.inference_provider() == "chatgpt"
        and not os.environ.get("SIGMA_CLOUD_SPONSOR_EMAIL", "").strip()
    ):
        log.error(
            "SIGMA sponsored ChatGPT configuration missing: set "
            "SIGMA_CLOUD_SPONSOR_EMAIL in the backend environment or the "
            "checkout-local .env. Sponsored inference is unavailable until configured."
        )


def _enable_lifecycle_diagnostics() -> None:
    """Deliver provider/section timing diagnostics to the actual backend console.

    Uvicorn's console configuration does not forward arbitrary application
    INFO loggers. Hosted deployments separately retain propagated records in
    the durable backend log; avoid duplicate console handlers on app reloads.
    """
    log = logging.getLogger("sigma.lifecycle")
    log.setLevel(logging.INFO)
    if any(handler.name == "sigma.lifecycle.console" for handler in log.handlers):
        return
    console = logging.StreamHandler()
    console.set_name("sigma.lifecycle.console")
    console.setFormatter(
        logging.Formatter(
            "%(asctime)s %(levelname)s %(name)s %(message)s",
            datefmt="%Y-%m-%dT%H:%M:%S",
        )
    )
    log.addHandler(console)


def create_app() -> FastAPI:
    load_local_config()
    _enable_lifecycle_diagnostics()
    _label_access_log()
    from sigma.storage import validate_startup

    validate_startup()
    _report_configuration_issues()
    from sigma.production_observability import start as start_observability

    start_observability()
    from sigma.api import app

    return app

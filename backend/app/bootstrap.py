"""Idempotent first-boot initialisation shared by the API and the worker."""

from __future__ import annotations

import logging
from collections.abc import Iterator
from contextlib import contextmanager

from sqlalchemy import func, select

from app.config import get_settings
from app.core.activity import audit
from app.core.files import file_lock
from app.core.security import hash_password
from app.db import session_scope
from app.models import User
from app.profile.service import candidate_ready, ensure_seeded

log = logging.getLogger("atlas.bootstrap")


_last_seed_error: str | None = None


@contextmanager
def first_boot_lock() -> Iterator[None]:
    """One process at a time creates first-boot rows (API and worker start together; the dashboard uploads CVs)."""
    with file_lock(get_settings().data_dir / ".bootstrap.lock"):
        yield


def seed_candidate() -> bool:
    """Set up the candidate if there is anything to set up from; True once a real profile exists.

    The worker calls this until it returns True, so a CV dropped into ``data/candidate/`` is picked up live."""
    global _last_seed_error
    try:
        with first_boot_lock(), session_scope() as s:
            if ensure_seeded(s):
                log.info("created the candidate profile")
            _last_seed_error = None
            return candidate_ready(s)
    except Exception as exc:  # noqa: BLE001 - e.g. a CV still being copied, or a damaged PDF
        if str(exc) != _last_seed_error:  # said once, not on every retry
            _last_seed_error = str(exc)
            log.warning("could not read the CV in %s yet: %s", get_settings().candidate_dir, exc)
        return False


def bootstrap() -> None:
    seed_candidate()
    with first_boot_lock():
        _bootstrap()


def _bootstrap() -> None:
    settings = get_settings()
    with session_scope() as s:
        if settings.admin_email and settings.admin_password:
            if not s.scalar(select(func.count(User.id))):
                user = User(
                    email=settings.admin_email.lower().strip(),
                    name="Owner",
                    password_hash=hash_password(settings.admin_password.get_secret_value()),
                    role="owner",
                )
                s.add(user)
                s.flush()
                audit("system", "user.bootstrap_owner", "user", user.id, {"email": user.email}, db=s)
                log.info("created owner account %s from ADMIN_EMAIL", user.email)
    try:  # company registry seed (provided by the discovery module)
        from app.sources.registry import seed_companies

        with session_scope() as s:
            added = seed_companies(s)
            if added:
                log.info("seeded %d companies into the registry", added)
    except ImportError:
        log.info("company registry seed not available yet")
    except Exception:  # pragma: no cover
        log.exception("company registry seeding failed")

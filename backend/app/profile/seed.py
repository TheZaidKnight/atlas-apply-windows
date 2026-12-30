"""First-boot knowledge base.

Your own profile lives in ``data/candidate/profile.json`` (ignored by git, so it never reaches the public
repository). If that file is missing, the profile starts empty and is filled in from your CV, uploaded in the
dashboard or saved as ``data/candidate/master_cv_v1.pdf``. Only with ``SEED_EXAMPLE_CANDIDATE=true`` (demos, tests)
does it start with the fictional example person from ``app/profile/example_profile.py``.

This is only read on first boot (empty database) or when no profile row exists: a profile saved in the database
always wins, so an older file can never overwrite newer edits.
"""

from __future__ import annotations

import logging

from app.config import get_settings
from app.profile.example_profile import example_cv, example_profile
from app.profile.schema import Basics, CVData, ProfileData

log = logging.getLogger(__name__)

PROFILE_FILE = "profile.json"


def empty_profile() -> ProfileData:
    return ProfileData(cv=CVData(basics=Basics(name="")))


def seed_profile() -> ProfileData:
    path = get_settings().candidate_dir / PROFILE_FILE
    if path.exists():
        try:
            return ProfileData.model_validate_json(path.read_text(encoding="utf-8"))
        except ValueError:
            log.exception("could not read %s; ignoring it", path)
    return example_profile() if get_settings().seed_example_candidate else empty_profile()


def seed_cv() -> CVData:
    return seed_profile().cv


__all__ = ["seed_profile", "seed_cv", "empty_profile", "example_profile", "example_cv"]

"""A clean install does nothing for nobody: no example person, no job search, until the user's own CV is read."""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest
from sqlalchemy import func, select

from app.agents.profile import _user_blocks, ingest_master_cv
from app.bootstrap import bootstrap, seed_candidate
from app.config import get_settings, reset_settings_cache
from app.db import init_db, reset_engine, session_scope
from app.llm.client import LLMNotConfigured
from app.models import CandidateProfile, HumanRequest, MasterCVVersion, Schedule, Task
from app.orchestrator import kinds, queue
from app.orchestrator.errors import DeferTask, PermanentError
from app.orchestrator.registry import load_handlers
from app.orchestrator.scheduler import Scheduler
from app.orchestrator.worker import Worker
from app.profile.example_profile import example_cv
from app.profile.service import candidate_ready, current_master_cv, get_profile
from tests.conftest import FakeLLM, make_ctx

FIXTURE_CV = Path(__file__).resolve().parent / "fixtures" / "example_cv.pdf"


@pytest.fixture
def clean(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A fresh install with an empty data folder and the default SEED_EXAMPLE_CANDIDATE."""
    data = tmp_path / "clean"
    monkeypatch.setenv("DATA_DIR", str(data))
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{data / 'atlas.db'}")
    monkeypatch.delenv("SEED_EXAMPLE_CANDIDATE")
    reset_settings_cache()
    reset_engine()
    init_db()
    bootstrap()
    return data


def _count(model, *where) -> int:
    with session_scope() as s:
        return s.scalar(select(func.count()).select_from(model).where(*where)) or 0


def _ready() -> bool:
    with session_scope() as s:
        return candidate_ready(s)


def _make_everything_due() -> None:
    Scheduler().sync()
    with session_scope() as s:
        for sch in s.scalars(select(Schedule)):
            sch.next_run_at = sch.next_run_at.replace(year=2020)


def test_clean_install_has_no_candidate_and_starts_no_search(clean) -> None:
    assert get_settings().seed_example_candidate is False
    assert _count(CandidateProfile) == _count(MasterCVVersion) == _count(HumanRequest) == 0
    assert get_profile().cv.basics.name == "" and not get_profile().facts
    assert not _ready()
    _make_everything_due()
    Scheduler().tick()
    with session_scope() as s:
        assert set(s.scalars(select(Task.kind))) == {kinds.INTEL_SPONSOR_REFRESH, kinds.INTEL_FX_REFRESH}


def test_worker_leaves_candidate_work_queued_until_ready(clean, monkeypatch) -> None:
    load_handlers()
    worker = Worker(threads=2)
    monkeypatch.setattr(worker, "_execute", lambda task: None)
    try:
        tid = queue.enqueue(kinds.DISCOVERY_RUN_ALL)
        worker._check_candidate()
        assert worker._fill_capacity() is False
        worker._candidate_ready = True
        assert worker._fill_capacity() is True and tid in worker.running
    finally:
        worker.executor.shutdown(wait=True)


def test_dropped_cv_is_read_and_becomes_the_profile(clean) -> None:
    (clean / "candidate").mkdir(exist_ok=True)
    shutil.copy(FIXTURE_CV, clean / "candidate" / "master_cv_v1.pdf")
    assert seed_candidate() is False and seed_candidate() is False  # queued once, not on every check
    assert _count(Task, Task.kind == kinds.PROFILE_INGEST_CV) == 1
    with session_scope() as s:
        version = current_master_cv(s)
        assert version.version_no == 1 and version.file_path == "candidate/master_cv_v1.pdf" and not version.structured
        vid = version.id
    cv = example_cv()
    cv.basics.name = "Someone Else"
    ctx = make_ctx(kinds.PROFILE_INGEST_CV, "profile", {"master_cv_version_id": vid},
                   llm=FakeLLM({"profile.extract_cv": cv.model_dump()}))
    assert ingest_master_cv(ctx, ctx.payload)["status"] == "updated"
    assert _ready() and seed_candidate() is True
    assert get_profile().cv.basics.name == "Someone Else"
    assert get_profile().facts == []  # nothing invented about the example person comes along
    _make_everything_due()
    Scheduler().tick()
    assert _count(Task, Task.kind == kinds.DISCOVERY_RUN_ALL) == 1  # held back until now


def test_cv_stored_without_claude_is_read_once_claude_is_there(clean, monkeypatch) -> None:
    (clean / "candidate").mkdir(exist_ok=True)
    shutil.copy(FIXTURE_CV, clean / "candidate" / "master_cv_v1.pdf")
    seed_candidate()
    task = queue.claim("w", {kinds.PROFILE_INGEST_CV})
    queue.complete(task.id, "w", 1, {"status": "stored_only"})
    seed_candidate()
    assert _count(Task, Task.kind == kinds.PROFILE_INGEST_CV) == 1
    monkeypatch.setattr("app.llm.client.llm_available", lambda: True)
    seed_candidate()
    assert _count(Task, Task.kind == kinds.PROFILE_INGEST_CV) == 2


def test_unreadable_cv_does_not_stop_the_start(clean) -> None:
    (clean / "candidate").mkdir(exist_ok=True)
    (clean / "candidate" / "master_cv_v1.pdf").write_bytes(b"half a file")
    bootstrap()
    assert _count(MasterCVVersion) == 0
    shutil.copy(FIXTURE_CV, clean / "candidate" / "master_cv_v1.pdf")
    seed_candidate()
    assert _count(MasterCVVersion) == 1


def test_signed_out_claude_postpones_reading_the_cv(clean) -> None:
    (clean / "candidate").mkdir(exist_ok=True)
    shutil.copy(FIXTURE_CV, clean / "candidate" / "master_cv_v1.pdf")
    seed_candidate()

    class SignedOut(FakeLLM):
        def structured(self, **kwargs):
            raise LLMNotConfigured("signed out")

    with session_scope() as s:
        vid = current_master_cv(s).id
    ctx = make_ctx(kinds.PROFILE_INGEST_CV, "profile", {"master_cv_version_id": vid}, llm=SignedOut())
    with pytest.raises(DeferTask):
        ingest_master_cv(ctx, ctx.payload)


def test_cv_goes_to_claude_code_as_text(monkeypatch) -> None:
    """Claude Code takes no attachments: sending the PDF itself failed every CV upload for good."""
    monkeypatch.setattr("app.agents.profile.credential_source", lambda: "claude_code")
    with session_scope() as s:
        version = current_master_cv(s)
        blocks = _user_blocks(version)
        assert isinstance(blocks, str) and "Zainab Hashmi" in blocks
        version.raw_text = " "
        with pytest.raises(PermanentError, match="no readable text"):
            _user_blocks(version)


def test_status_and_uploading_a_cv(client) -> None:
    body = client.get("/api/system/status").json()
    assert body["candidate_ready"] is True and body["has_master_cv"] is True
    r = client.post("/api/master-cv", files={"file": ("cv.pdf", FIXTURE_CV.read_bytes(), "application/pdf")})
    assert r.status_code == 200, r.text
    assert _count(Task, Task.kind == kinds.PROFILE_INGEST_CV) == 1

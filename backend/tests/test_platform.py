"""Things that differ between Windows and POSIX: locks, paths, the Claude Code launcher, MIME types, SQLite workers."""

from __future__ import annotations

import mimetypes
import os
import subprocess
import sys
import threading
from pathlib import Path

import pytest
from sqlalchemy import select
from sqlalchemy.engine import make_url

import app.main  # noqa: F401 - pins the MIME types
from app.config import PROJECT_ROOT, Settings
from app.core.files import LockTimeout, file_lock, replace_file
from app.db import session_scope
from app.llm import claude_code
from app.models import Task, TaskStatus
from app.orchestrator import queue

BACKEND = Path(__file__).resolve().parents[1]
windows_only = pytest.mark.skipif(os.name != "nt", reason="Windows only")


def test_lock_excludes_another_process(tmp_path: Path) -> None:
    path = tmp_path / "x.lock"
    code = ("import sys, pathlib; from app.core.files import file_lock, LockTimeout\n"
            "try:\n  with file_lock(pathlib.Path(sys.argv[1]), 0.2): print('got it')\n"
            "except LockTimeout: print('busy')")

    def other() -> str:
        return subprocess.run([sys.executable, "-c", code, str(path)], cwd=BACKEND, capture_output=True,
                              text=True, timeout=60).stdout.strip()

    with file_lock(path):
        assert other() == "busy"
        with pytest.raises(LockTimeout), file_lock(path, 0.2):
            pass
    assert other() == "got it"


def test_replace_waits_for_a_reader(tmp_path: Path) -> None:
    src, dest = tmp_path / "new", tmp_path / "cur"
    src.write_text("new")
    dest.write_text("old")
    reader = open(dest)  # noqa: SIM115 - e.g. the API is serving it; Windows refuses the replace meanwhile
    timer = threading.Timer(0.4, reader.close)
    timer.start()
    replace_file(src, dest)
    timer.join()
    assert dest.read_text() == "new"


def test_relative_paths_do_not_depend_on_the_working_directory(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)
    for var in ("DATA_DIR", "DATABASE_URL"):
        monkeypatch.delenv(var)
    s = Settings(_env_file=None, data_dir="./data", database_url="sqlite:///./data/atlas.db")
    assert s.data_dir == PROJECT_ROOT / "data" and s.is_sqlite
    assert Path(make_url(s.resolved_database_url).database) == PROJECT_ROOT / "data" / "atlas.db"
    absolute = f"sqlite:///{tmp_path / 'a.db'}"
    assert Path(make_url(Settings(_env_file=None, database_url=absolute).database_url).database) == tmp_path / "a.db"
    for other in ("sqlite://", "sqlite:///:memory:", "postgresql+psycopg://u:p%40x@h/db"):
        assert Settings(_env_file=None, database_url=other).database_url == other


def test_dashboard_scripts_have_a_script_mime_type() -> None:
    assert mimetypes.guess_type("index-abc.js")[0] == "text/javascript"
    assert mimetypes.guess_type("index-abc.css")[0] == "text/css"


NEW_SHIM = '@ECHO off\r\n"%dp0%\\node_modules\\@anthropic-ai\\claude-code\\bin\\claude.exe"   %*\r\n'
OLD_SHIM = ('@ECHO off\r\nendLocal & goto #_undefined_# 2>NUL || title %COMSPEC% & '
            '"%_prog%"  "%dp0%\\node_modules\\@anthropic-ai\\claude-code\\cli.js" %*\r\n')


@windows_only
@pytest.mark.parametrize(("shim", "target"), [(NEW_SHIM, "bin/claude.exe"), (OLD_SHIM, "cli.js")])
def test_npm_shim_is_resolved_to_the_real_program(tmp_path: Path, shim: str, target: str) -> None:
    cmd = tmp_path / "claude.cmd"
    cmd.write_text(shim)
    with pytest.raises(claude_code.ClaudeCodeError, match="reinstall"):
        claude_code.cli_argv(str(cmd))
    program = tmp_path / "node_modules/@anthropic-ai/claude-code" / target
    program.parent.mkdir(parents=True)
    program.touch()
    (tmp_path / "node.exe").touch()
    argv = claude_code.cli_argv(str(cmd))
    assert Path(argv[-1]) == program
    assert len(argv) == 1 or Path(argv[0]) == tmp_path / "node.exe"


@windows_only
def test_cmd_shim_is_preferred_over_npms_shell_script(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.undo()  # the real find_cli (the shared fixture replaces it)
    monkeypatch.setenv("ATLAS_ENV_FILE", "")
    monkeypatch.setenv("PATH", str(tmp_path))
    (tmp_path / "claude").write_text("#!/bin/sh\n")
    (tmp_path / "claude.cmd").write_text(NEW_SHIM)
    assert Path(claude_code.find_cli()).name.lower() == "claude.cmd"


def test_two_worker_processes_never_run_the_same_task() -> None:
    """SQLite has no SKIP LOCKED: the conditional UPDATE in ``claim`` must be enough, also between processes."""
    ids = {queue.enqueue("demo.kind", {}, agent="test") for _ in range(60)}
    code = ("import sys\nfrom app.orchestrator import queue\n"
            "while (t := queue.claim(sys.argv[1], {'demo.kind'})):\n"
            "  assert queue.complete(t.id, sys.argv[1], t.attempts, {}); print(t.id)")
    procs = [subprocess.Popen([sys.executable, "-c", code, f"w{i}"], cwd=BACKEND, stdout=subprocess.PIPE,
                              stderr=subprocess.PIPE, text=True) for i in range(4)]
    done: list[int] = []
    for p in procs:
        out, err = p.communicate(timeout=90)
        assert p.returncode == 0, err
        done += [int(x) for x in out.split()]
    assert sorted(done) == sorted(ids)
    with session_scope() as s:
        assert set(s.scalars(select(Task.status).where(Task.id.in_(ids)))) == {TaskStatus.SUCCEEDED.value}


def test_same_dedupe_key_from_many_threads_makes_one_task() -> None:
    results: list[int] = []
    barrier = threading.Barrier(8)

    def go() -> None:
        barrier.wait()
        results.append(queue.enqueue("demo.kind", {}, agent="test", dedupe_key="same"))

    threads = [threading.Thread(target=go) for _ in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert len(results) == 8 and len(set(results)) == 1

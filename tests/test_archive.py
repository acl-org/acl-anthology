"""Tests for the Makefile archive target."""

import os
import subprocess
from pathlib import Path

import pytest

MAKEFILE = Path(__file__).resolve().parents[1] / "Makefile"


@pytest.fixture
def archive_env(tmp_path):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    rclone = bin_dir / "rclone"
    rclone.write_text(
        "#!/bin/bash\n"
        'if [[ "$1" == listremotes ]]; then echo dropbox:; exit 0; fi\n'
        'printf "%s|%s\\n" "$2" "$3" >> "$ARCHIVE_LOG"\n'
        'if [[ "${FAIL_SOURCE:-}" == "$2" ]]; then exit 1; fi\n'
    )
    rclone.chmod(0o755)
    log = tmp_path / "copies.log"
    env = os.environ | {
        "PATH": f"{bin_dir}:{os.environ['PATH']}",
        "ARCHIVE_LOG": str(log),
        "HOME": str(tmp_path),
    }
    return env, log


def run_archive(tmp_path, env, *args):
    return subprocess.run(
        ["make", "-f", str(MAKEFILE), "archive", *args],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )


def test_archive_defaults_to_each_ingestion_directory(tmp_path, archive_env):
    env, log = archive_env
    root = tmp_path / "ingestion"
    (root / "2024-first event").mkdir(parents=True)
    (root / "2026-second").mkdir()
    (root / "not-a-directory").write_text("ignored")

    result = run_archive(tmp_path, env)

    assert result.returncode == 0, result.stdout + result.stderr
    assert log.read_text().splitlines() == [
        "ingestion/2024-first event|dropbox:Anthology/ingests/2024/2024-first event",
        "ingestion/2026-second|dropbox:Anthology/ingests/2026/2026-second",
    ]


def test_archive_explicit_directory_still_expands_home(tmp_path, archive_env):
    env, log = archive_env
    (tmp_path / "2025-event").mkdir()
    (tmp_path / "ingestion" / "2026-other").mkdir(parents=True)

    result = run_archive(tmp_path, env, "DIR=~/2025-event/")

    assert result.returncode == 0, result.stdout + result.stderr
    assert log.read_text().splitlines() == [
        f"{tmp_path}/2025-event/|dropbox:Anthology/ingests/2025/2025-event"
    ]


def test_archive_without_directories_is_noop(tmp_path, archive_env):
    env, log = archive_env
    (tmp_path / "ingestion").mkdir()

    result = run_archive(tmp_path, env)

    assert result.returncode == 0, result.stdout + result.stderr
    assert "No ingestion directories" in result.stdout
    assert not log.exists()


def test_archive_stops_on_copy_failure(tmp_path, archive_env):
    env, log = archive_env
    root = tmp_path / "ingestion"
    (root / "2024-first").mkdir(parents=True)
    (root / "2025-second").mkdir()
    env["FAIL_SOURCE"] = "ingestion/2024-first"

    result = run_archive(tmp_path, env)

    assert result.returncode != 0
    assert log.read_text().splitlines() == [
        "ingestion/2024-first|dropbox:Anthology/ingests/2024/2024-first"
    ]

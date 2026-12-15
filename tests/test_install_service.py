"""Basic checks of install_service.sh that need neither root nor systemd."""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest

PROJECT_DIR = Path(__file__).resolve().parent.parent
SCRIPT = PROJECT_DIR / "deploy" / "install_service.sh"

pytestmark = pytest.mark.skipif(
    shutil.which("bash") is None,
    reason="bash is not available",
)


def run_script(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["bash", str(SCRIPT), *args],
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )


def test_syntax() -> None:
    result = subprocess.run(
        ["bash", "-n", str(SCRIPT)],
        capture_output=True,
        text=True,
        check=False,
    )

    assert result.returncode == 0, result.stderr


def test_help() -> None:
    result = run_script("--help")

    assert result.returncode == 0
    assert "Usage:" in result.stdout
    for option in (
        "--user",
        "--group",
        "--project-dir",
        "--python",
        "--env-file",
        "--service-name",
        "--uninstall",
    ):
        assert option in result.stdout
    # The default project directory is the repository root, not deploy/.
    assert f"(default: {PROJECT_DIR})" in result.stdout


def test_unknown_option() -> None:
    result = run_script("--bogus")

    assert result.returncode == 1
    assert "Unknown option: --bogus" in result.stderr


def test_option_requires_value() -> None:
    result = run_script("--user")

    assert result.returncode == 1
    assert "--user requires a value" in result.stderr


@pytest.mark.skipif(
    hasattr(os, "geteuid") and os.geteuid() == 0,
    reason="must run as an unprivileged user",
)
def test_requires_root() -> None:
    result = run_script()

    assert result.returncode == 1
    assert "Run this installer as root" in result.stderr


def test_contains_no_hardcoded_user_paths() -> None:
    content = SCRIPT.read_text(encoding="utf-8")

    assert "/home/" not in content


def test_unit_runs_this_package_as_an_unprivileged_service() -> None:
    content = SCRIPT.read_text(encoding="utf-8")

    assert 'readonly PACKAGE="sws12500_sensor_collector"' in content
    assert 'SERVICE_NAME="sws12500-sensors"' in content
    assert "ExecStart=${PYTHON_BIN} -m ${PACKAGE}" in content
    assert "Refusing to run the service as root" in content


def test_unit_may_bind_to_port_80_and_nothing_more() -> None:
    content = SCRIPT.read_text(encoding="utf-8")

    assert "AmbientCapabilities=CAP_NET_BIND_SERVICE" in content
    assert "CapabilityBoundingSet=CAP_NET_BIND_SERVICE" in content
    assert "NoNewPrivileges=true" in content
    assert "RestrictAddressFamilies=AF_UNIX AF_INET AF_INET6" in content


def test_package_directory_matches_the_installer() -> None:
    assert (PROJECT_DIR / "src" / "sws12500_sensor_collector" / "service.py").is_file()

"""Basic checks of install_service.sh that need neither root nor systemd."""

from __future__ import annotations

import os
import re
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


def function_source(name: str) -> str:
    """Return the definition of one top-level function of the installer."""
    match = re.search(
        rf"^{re.escape(name)}\(\) \{{\n.*?^\}}\n",
        SCRIPT.read_text(encoding="utf-8"),
        re.MULTILINE | re.DOTALL,
    )
    assert match is not None, name

    return match.group(0)


def run_with_functions(
    names: list[str], snippet: str
) -> subprocess.CompletedProcess[str]:
    """Run a bash snippet that can call the given installer functions."""
    definitions = "\n".join(function_source(name) for name in names)

    return subprocess.run(
        ["bash", "-c", 'eval "$1"; eval "$2"', "bash", definitions, snippet],
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )


def call_function(
    name: str, *args: str, cwd: Path
) -> subprocess.CompletedProcess[str]:
    """Run one function of the installer on its own; this needs no root."""
    return subprocess.run(
        [
            "bash",
            "-c",
            # Define only that function, then call it with the arguments.
            'eval "$1"; shift; "$@"',
            "bash",
            function_source(name),
            name,
            *args,
        ],
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
        cwd=cwd,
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


class TestAbsolutePath:
    def test_absolute_path_is_kept(self, tmp_path: Path) -> None:
        result = call_function("absolute_path", "/etc/collector/.env", cwd=tmp_path)

        assert (result.returncode, result.stderr) == (0, "")
        assert result.stdout == "/etc/collector/.env\n"

    @pytest.mark.parametrize("given", [".env.production", "./.env.production"])
    def test_relative_path_starts_at_the_current_directory(
        self, tmp_path: Path, given: str
    ) -> None:
        cwd = tmp_path.resolve()

        result = call_function("absolute_path", given, cwd=cwd)

        assert (result.returncode, result.stderr) == (0, "")
        assert result.stdout == f"{cwd}/.env.production\n"

    def test_symbolic_link_is_not_resolved(self, tmp_path: Path) -> None:
        # The interpreter of a virtual environment is a link; resolving it
        # would start the system Python without the installed package.
        cwd = tmp_path.resolve()
        (cwd / "real-python").touch()
        (cwd / "python").symlink_to("real-python")

        result = call_function("absolute_path", "python", cwd=cwd)

        assert result.stdout == f"{cwd}/python\n"

    def test_unit_paths_are_made_absolute(self) -> None:
        content = SCRIPT.read_text(encoding="utf-8")

        assert 'PYTHON_BIN="$(absolute_path "${PYTHON_BIN:-' in content
        assert 'ENV_FILE="$(absolute_path "${ENV_FILE:-' in content


class TestStagedUnit:
    SNIPPET = """
set -Eeuo pipefail
PACKAGE=sws12500_sensor_collector
SERVICE_NAME=demo-collector
SERVICE_USER=sensors
SERVICE_GROUP=sensors
PROJECT_DIR=/opt/demo
PYTHON_BIN=/opt/demo/.venv/bin/python
ENV_FILE=/opt/demo/.env
SERVICE_FILE=/nonexistent/systemd/demo-collector.service
STAGING_DIR=
STAGED_SERVICE_FILE=
create_service_file
printf '%s\\n' "${STAGED_SERVICE_FILE}"
cat "${STAGED_SERVICE_FILE}"
"""

    def test_unit_is_staged_under_its_final_name_and_cleaned_up(self) -> None:
        result = run_with_functions(
            ["remove_staging_dir", "create_service_file"], self.SNIPPET
        )

        assert (result.returncode, result.stderr) == (0, "")

        staged_file, _, unit = result.stdout.partition("\n")

        # systemd-analyze verifies a unit only under its real name.
        assert Path(staged_file).name == "demo-collector.service"
        assert "User=sensors\nGroup=sensors\n" in unit
        assert "EnvironmentFile=/opt/demo/.env\n" in unit
        assert (
            "ExecStart=/opt/demo/.venv/bin/python -m sws12500_sensor_collector\n"
            in unit
        )

        # The staging directory is removed when the installer exits.
        assert not Path(staged_file).parent.exists()

    def test_unit_is_verified_before_it_replaces_the_installed_one(self) -> None:
        steps = [line.strip() for line in function_source("main").splitlines()]

        assert (
            steps.index("create_service_file")
            < steps.index("verify_service_file")
            < steps.index("install_service_file")
            < steps.index("enable_service")
        )
        assert 'systemd-analyze verify "${STAGED_SERVICE_FILE}"' in function_source(
            "verify_service_file"
        )
        assert "SERVICE_FILE}" not in function_source("create_service_file").replace(
            "STAGED_SERVICE_FILE}", ""
        )
        assert '"${STAGED_SERVICE_FILE}" \\\n        "${SERVICE_FILE}"' in (
            function_source("install_service_file")
        )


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

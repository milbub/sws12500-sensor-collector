"""Keep .env.example and the README in sync with the variables the code reads."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from sws12500_sensor_collector.config import (
    DEFAULT_LOG_LEVEL,
    LOG_LEVELS,
    Settings,
)
from sws12500_sensor_collector.sensors import DEFAULT_SENSOR_NAMES

PROJECT_DIR = Path(__file__).resolve().parent.parent
SOURCE_DIR = PROJECT_DIR / "src" / "sws12500_sensor_collector"
ENV_EXAMPLE = PROJECT_DIR / ".env.example"
README = PROJECT_DIR / "README.md"

ENV_READ_PATTERN = re.compile(
    r"(?:getenv|env_bool|env_float|env_int|env_log_level|env_csv_set"
    r"|env_sensor_map)"
    r'\(\s*"([A-Z][A-Z0-9_]+)"'
)


def variables_read_by_code() -> set[str]:
    names: set[str] = set()

    for path in SOURCE_DIR.glob("*.py"):
        names.update(ENV_READ_PATTERN.findall(path.read_text(encoding="utf-8")))

    return names


def parse_env_file(path: Path) -> dict[str, str]:
    values: dict[str, str] = {}

    for line in path.read_text(encoding="utf-8").splitlines():
        stripped = line.strip()

        if not stripped or stripped.startswith("#"):
            continue

        name, _, value = stripped.partition("=")
        values[name.strip()] = value.strip()

    return values


def test_code_reads_known_variables() -> None:
    # Guards the regex above: if it stops matching, the sync tests below
    # would pass vacuously.
    assert {
        "STATION_ID",
        "SENSOR_NAMES",
        "LOG_LEVEL",
        "INFLUX_RECOVERY_HOLD_SECONDS",
    } <= variables_read_by_code()


@pytest.mark.parametrize("document", [ENV_EXAMPLE, README], ids=lambda p: p.name)
def test_every_variable_is_documented(document: Path) -> None:
    text = document.read_text(encoding="utf-8")

    missing = sorted(
        name for name in variables_read_by_code() if name not in text
    )

    assert missing == []


def test_env_example_uses_systemd_syntax() -> None:
    for line in ENV_EXAMPLE.read_text(encoding="utf-8").splitlines():
        stripped = line.strip()

        if not stripped or stripped.startswith("#"):
            continue

        assert re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*=.*", stripped), line


def test_env_example_is_a_valid_configuration(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    for name, value in parse_env_file(ENV_EXAMPLE).items():
        monkeypatch.setenv(name, value)

    settings = Settings.from_environment()

    assert settings.influx_enabled is False


def test_commented_examples_are_valid(monkeypatch: pytest.MonkeyPatch) -> None:
    # Commented-out NAME=value lines show defaults or examples; uncommenting
    # any of them must still give a valid configuration.
    for name, value in parse_env_file(ENV_EXAMPLE).items():
        monkeypatch.setenv(name, value)

    for line in ENV_EXAMPLE.read_text(encoding="utf-8").splitlines():
        match = re.fullmatch(r"#([A-Z][A-Z0-9_]*)=(.*)", line.strip())

        if match is not None and match.group(2):
            monkeypatch.setenv(match.group(1), match.group(2))

    Settings.from_environment()


# --- README configuration table ---------------------------------------------

CONFIGURATION_ROW = re.compile(
    r"^\| `([A-Z][A-Z0-9_]+)` \| ([^|]+) \| (.+) \|$",
    re.MULTILINE,
)

NO_DEFAULT = "–"

# A Default cell is a value, a dash, or a dash with a mark in parentheses
# saying when the variable is required.
REQUIRED_MARK = re.compile(r"– \(required(?: (with .+))?\)")
MINIMAL_ENVIRONMENT = {"STATION_ID": "station", "STATION_KEY": "key"}


def configuration_table() -> dict[str, tuple[str, str]]:
    """Return ``{variable: (required, default)}`` from the README table.

    ``required`` is ``"yes"``, ``"no"`` or the condition written in the
    Default cell, e.g. ``"with `INFLUX_ENABLED=true`"``.
    """
    # Other README tables have rows of the same shape, so only the
    # Configuration section is read.
    section = re.search(
        r"^## Configuration\n(.*?)^## ",
        README.read_text(encoding="utf-8"),
        re.MULTILINE | re.DOTALL,
    )
    assert section is not None

    table: dict[str, tuple[str, str]] = {}

    for name, cell, _ in CONFIGURATION_ROW.findall(section.group(1)):
        cell = cell.strip()
        mark = REQUIRED_MARK.fullmatch(cell)

        if mark is not None:
            table[name] = (mark.group(1) or "yes", NO_DEFAULT)
        else:
            # Anything else in parentheses would be an unknown mark.
            assert "required" not in cell, (name, cell)
            table[name] = ("no", cell)

    return table


def as_documented(value: object) -> str:
    """Format a setting the way the README writes its default."""
    if isinstance(value, bool):
        return "true" if value else "false"

    if isinstance(value, float) and value.is_integer():
        return str(int(value))

    return str(value)


def minimal_settings(monkeypatch: pytest.MonkeyPatch) -> Settings:
    for name, value in MINIMAL_ENVIRONMENT.items():
        monkeypatch.setenv(name, value)

    return Settings.from_environment()


def test_configuration_table_lists_exactly_the_variables_read() -> None:
    assert set(configuration_table()) == variables_read_by_code()


def test_configuration_table_required_marks(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    table = configuration_table()

    assert {required for required, _ in table.values()} == {
        "yes",
        "no",
        "with `INFLUX_ENABLED=true`",
    }

    always = {name for name, (required, _) in table.items() if required == "yes"}
    for_influx = {
        name
        for name, (required, _) in table.items()
        if required.startswith("with")
    }

    assert always == set(MINIMAL_ENVIRONMENT)

    # The variables without a mark really are optional.
    minimal_settings(monkeypatch)

    for name in always:
        monkeypatch.delenv(name)

        with pytest.raises(ValueError, match=name):
            Settings.from_environment()

        monkeypatch.setenv(name, MINIMAL_ENVIRONMENT[name])

    monkeypatch.setenv("INFLUX_ENABLED", "true")

    with pytest.raises(ValueError) as error:
        Settings.from_environment()

    # Exactly the conditionally required ones are reported as missing.
    assert set(re.findall(r"INFLUX_[A-Z_]+", str(error.value))) == for_influx

    for name in for_influx:
        monkeypatch.setenv(name, "value")

    assert Settings.from_environment().influx_enabled is True


def test_configuration_table_defaults_match_the_code(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings = minimal_settings(monkeypatch)
    table = configuration_table()
    checked = 0

    for name, (required, default) in table.items():
        if required != "no":
            continue

        if name == "LOG_LEVEL":
            assert default == f"`{DEFAULT_LOG_LEVEL}`"
            row = re.search(
                r"^\| `LOG_LEVEL` .*$",
                README.read_text(encoding="utf-8"),
                re.MULTILINE,
            )
            assert row is not None
            # The description names exactly the accepted levels.
            assert set(re.findall(r"`([A-Z]+)`", row.group(0))) == set(
                LOG_LEVELS
            )
        elif name == "SENSOR_NAMES":
            # No names are configured; the documented default is the
            # built-in name of every sensor.
            assert settings.sensor_names == {}
            documented_names = re.findall(r"`([^`]+)`", default)
            assert "…" in default
            assert set(documented_names) <= set(DEFAULT_SENSOR_NAMES.values())
            assert {"Outdoor", "Indoor", "Channel 1", "Channel 7"} == set(
                documented_names
            )
        else:
            value = getattr(settings, name.lower())

            if default == NO_DEFAULT:
                # No default: the setting is empty.
                assert not value, name
            else:
                literal = re.fullmatch(r"`([^`]+)`", default)
                assert literal is not None, (name, default)
                assert as_documented(value) == literal.group(1), name

        checked += 1

    assert checked == len(table) - 4

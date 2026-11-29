"""Settings fail at startup on a missing variable, instead of falling back to a default that
would be wrong in production."""

import pytest
from django.core.exceptions import ImproperlyConfigured

from config.settings import env


def test_env_returns_the_value(monkeypatch):
    monkeypatch.setenv("WF_TEST_VAR", "x")
    assert env("WF_TEST_VAR") == "x"


def test_env_falls_back_to_an_explicit_default(monkeypatch):
    monkeypatch.delenv("WF_TEST_VAR", raising=False)
    assert env("WF_TEST_VAR", "fallback") == "fallback"


def test_env_without_a_default_is_required(monkeypatch):
    monkeypatch.delenv("WF_TEST_VAR", raising=False)
    with pytest.raises(ImproperlyConfigured, match="WF_TEST_VAR is not set"):
        env("WF_TEST_VAR")


def _import_settings(**env_overrides: str):
    """Import config.settings in a fresh interpreter: it is evaluated once per process."""
    import os
    import subprocess
    import sys

    env = {**os.environ, **env_overrides}
    return subprocess.run(
        [sys.executable, "-c", "import config.settings"],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )


def test_the_local_development_key_is_refused_when_debug_is_off():
    result = _import_settings(DJANGO_DEBUG="false", DJANGO_SECRET_KEY="dev-insecure-local-only")
    assert result.returncode != 0
    assert "local development key" in result.stderr


def test_a_real_key_is_accepted_when_debug_is_off():
    result = _import_settings(DJANGO_DEBUG="false", DJANGO_SECRET_KEY="a-real-production-key")
    assert result.returncode == 0, result.stderr

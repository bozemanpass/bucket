import os
from unittest.mock import patch

import pytest

from bucket.config import _expand_env_vars, select_provider


class TestExpandEnvVars:
    def test_plain_string_unchanged(self):
        assert _expand_env_vars("hello") == "hello"

    def test_variable_substituted(self):
        with patch.dict(os.environ, {"TOKEN": "abc"}):
            assert _expand_env_vars({"access-token": "${TOKEN}"}) == {"access-token": "abc"}

    def test_default_used_when_unset(self):
        with patch.dict(os.environ, {}, clear=True):
            assert _expand_env_vars("${REGION:-nyc3}") == "nyc3"

    def test_unset_without_default_exits(self):
        with patch.dict(os.environ, {}, clear=True):
            with pytest.raises(SystemExit):
                _expand_env_vars("${MISSING}")


class TestSelectProvider:
    def test_single_section_detected(self):
        assert select_provider({"digital-ocean": {}}) == "digital-ocean"

    def test_explicit_provider_key(self):
        assert select_provider({"provider": "digital-ocean", "digital-ocean": {}}) == "digital-ocean"

    def test_no_section_exits(self):
        with pytest.raises(SystemExit):
            select_provider({"unrelated": {}})

    def test_explicit_provider_without_section_exits(self):
        with pytest.raises(SystemExit):
            select_provider({"provider": "digital-ocean"})

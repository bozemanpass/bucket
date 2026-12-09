import os
from unittest.mock import patch

import pytest

from bucket.config import _expand_env_vars, get_cors_rules, select_provider
from bucket.types import Config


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


def _cfg(cors):
    return Config(provider_name="digital-ocean", provider_config={}, region="nyc3", cors=cors)


class TestCorsRules:
    def test_single_rule_with_defaults(self):
        (rule,) = get_cors_rules(_cfg({"site": {"origins": "https://example.com"}}), "site")
        assert rule.origins == ["https://example.com"]
        assert rule.methods == ["GET", "HEAD"]
        assert rule.headers == [] and rule.expose_headers == [] and rule.max_age is None

    def test_list_of_rules(self):
        cors = {
            "app": [
                {"origins": ["https://a.example", "https://b.example"], "methods": ["get", "put"], "headers": "*"},
                {"origins": "*", "methods": "GET", "expose-headers": ["ETag"], "max-age": 3600},
            ]
        }
        first, second = get_cors_rules(_cfg(cors), "app")
        assert first.methods == ["GET", "PUT"] and first.headers == ["*"]
        assert second.expose_headers == ["ETag"] and second.max_age == 3600

    @pytest.mark.parametrize(
        "cors",
        [
            None,
            {"other": {"origins": "*"}},
            {"site": {"methods": "GET"}},
            {"site": {"origins": "*", "methods": "PATCH"}},
            {"site": {"origins": "*", "max-age": "soon"}},
            {"site": {"origins": "*", "origin": "typo"}},
            {"site": {"origins": [1, 2]}},
            {"site": []},
            {"site": "*"},
        ],
    )
    def test_invalid_config_exits(self, cors):
        with pytest.raises(SystemExit):
            get_cors_rules(_cfg(cors), "site")

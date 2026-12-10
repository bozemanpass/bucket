import os
import re
from pathlib import Path

from bucket import constants
from bucket.di import d
from bucket.factory import yaml
from bucket.log import debug, fatal_error
from bucket.provider import CORS_METHODS, CorsRule
from bucket.providers import KNOWN_PROVIDERS
from bucket.types import Config

_env_var_pattern = re.compile(r"\$\{([^}]+)\}")


def _expand_env_vars(value):
    if isinstance(value, str):

        def _replace(match):
            expr = match.group(1)
            if ":-" in expr:
                var_name, default = expr.split(":-", 1)
                return os.environ.get(var_name, default)
            else:
                if expr not in os.environ:
                    fatal_error(f"Environment variable '{expr}' referenced in config is not set")
                return os.environ[expr]

        return _env_var_pattern.sub(_replace, value)
    elif isinstance(value, dict):
        return {k: _expand_env_vars(v) for k, v in value.items()}
    elif isinstance(value, list):
        return [_expand_env_vars(item) for item in value]
    return value


def resolve_config_file_path(config_file_name: str) -> str:
    if not config_file_name:
        config_file_name = constants.default_config_file_path
    return str(Path(os.path.expanduser(config_file_name)))


def _load_config_data(config_file_name: str):
    config_path = Path(resolve_config_file_path(config_file_name))
    if not config_path.exists():
        fatal_error(f"Error: Config file: {config_path} not found. Run 'bucket init' to create it.")
    with open(config_path, "r") as f:
        config = _expand_env_vars(yaml().load(f))
    if not isinstance(config, dict):
        fatal_error(f"Error: Config file: {config_path} is empty or not a YAML mapping")
    if d.opt and d.opt.debug:
        debug(f"Loaded config file: {config_path}")
    return config


def require_key(section, key, section_name):
    if not isinstance(section, dict) or key not in section or section[key] in (None, ""):
        fatal_error(f"Required key '{key}' not found in '{section_name}' section of config file")
    return section[key]


def select_provider(config: dict) -> str:
    provider_name = config.get("provider")
    if not provider_name:
        found = [p for p in KNOWN_PROVIDERS if p in config]
        if len(found) == 0:
            fatal_error("No provider section found in config file. Expected one of: " + ", ".join(KNOWN_PROVIDERS))
        if len(found) > 1:
            fatal_error("Multiple provider sections found in config file. Please add a 'provider:' key to select one.")
        provider_name = found[0]
    if provider_name not in config:
        fatal_error(f"Provider '{provider_name}' specified but no '{provider_name}' section found in config file")
    return provider_name


def get(config_file_name: str) -> Config:
    config = _load_config_data(config_file_name)
    provider_name = select_provider(config)
    provider_config = config[provider_name]
    return Config(
        provider_name=provider_name,
        provider_config=provider_config,
        region=str(require_key(provider_config, "region", provider_name)),
        cors=config.get("cors"),
    )


def _get_string_list(rule, key, section_name, required=False) -> list:
    """A rule value that may be one string or a list of strings."""
    value = rule.get(key)
    if value is None or value == []:
        if required:
            fatal_error(f"Required key '{key}' not found in '{section_name}' section of config file")
        return []
    if isinstance(value, str):
        value = [value]
    if not isinstance(value, list) or not all(isinstance(v, str) and v for v in value):
        fatal_error(f"Config key '{key}' in '{section_name}' must be a string or a list of strings")
    return [str(v) for v in value]


def _get_cors_rule(rule, section_name) -> CorsRule:
    if not isinstance(rule, dict):
        fatal_error(f"CORS rule '{section_name}' must be a mapping")
    unknown = sorted(set(rule) - {"origins", "methods", "headers", "expose-headers", "max-age"})
    if unknown:
        fatal_error(f"Unknown key(s) in CORS rule '{section_name}': {', '.join(unknown)}")
    methods = [m.upper() for m in _get_string_list(rule, "methods", section_name)] or ["GET", "HEAD"]
    bad = [m for m in methods if m not in CORS_METHODS]
    if bad:
        fatal_error(f"CORS rule '{section_name}' has invalid method(s) {', '.join(bad)}: use {', '.join(CORS_METHODS)}")
    max_age = rule.get("max-age")
    if max_age is not None and (isinstance(max_age, bool) or not isinstance(max_age, int) or max_age < 0):
        fatal_error(f"Config key 'max-age' in '{section_name}' must be a whole number of seconds")
    return CorsRule(
        origins=_get_string_list(rule, "origins", section_name, required=True),
        methods=methods,
        headers=_get_string_list(rule, "headers", section_name),
        expose_headers=_get_string_list(rule, "expose-headers", section_name),
        max_age=max_age,
    )


def get_cors_rules(cfg: Config, name: str) -> list:
    """The CorsRule objects for a named entry in the config file's 'cors' section. An entry
    is one rule (a mapping), or a list of rules."""
    configs = cfg.cors
    if not configs:
        fatal_error(f"CORS configuration '{name}' not found: the config file has no 'cors' section")
    if not isinstance(configs, dict):
        fatal_error("The 'cors' section of the config file must be a mapping of names to CORS configurations")
    if name not in configs:
        fatal_error(f"CORS configuration '{name}' not found in config file. Available: {', '.join(configs.keys())}")
    entry = configs[name]
    section_name = f"cors.{name}"
    if isinstance(entry, list):
        if not entry:
            fatal_error(f"CORS configuration '{section_name}' has no rules")
        return [_get_cors_rule(rule, f"{section_name}[{i}]") for i, rule in enumerate(entry)]
    return [_get_cors_rule(entry, section_name)]


def write_new(config_file_name: str, provider_name: str, provider_config: dict) -> str:
    """Write a fresh config file holding one provider section, readable only by its owner,
    and return its path."""
    config_path = Path(resolve_config_file_path(config_file_name))
    config_path.parent.mkdir(parents=True, exist_ok=True)
    # Create the file with owner-only permissions from the start: it holds an API token.
    fd = os.open(config_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    writer = yaml()
    writer.width = 4096  # Don't wrap long values, such as file paths, onto a second line.
    with os.fdopen(fd, "w") as f:
        writer.dump({provider_name: provider_config}, f)
    os.chmod(config_path, 0o600)
    return str(config_path)

import os
import re
from pathlib import Path

from bucket import constants
from bucket.di import d
from bucket.factory import yaml
from bucket.log import debug, fatal_error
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
    )


def write_new(config_file_name: str, provider_name: str, provider_config: dict) -> str:
    """Write a fresh config file holding one provider section, readable only by its owner,
    and return its path."""
    config_path = Path(resolve_config_file_path(config_file_name))
    config_path.parent.mkdir(parents=True, exist_ok=True)
    # Create the file with owner-only permissions from the start: it holds an API token.
    fd = os.open(config_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        yaml().dump({provider_name: provider_config}, f)
    os.chmod(config_path, 0o600)
    return str(config_path)

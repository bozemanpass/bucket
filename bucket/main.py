import json
import os
from importlib import metadata

import click

from bucket import config
from bucket import constants
from bucket.di import d
from bucket.log import fatal_error, output
from bucket.provider import ProviderError
from bucket.providers import create_provider
from bucket.subcommands import (
    check,
    create,
    create_key,
    destroy,
    info,
    init,
    list,
    list_keys,
    regions,
    remove_cors,
    revoke_key,
    set_cors,
)
from bucket.types import CliOptions, MainCmdCtx

CLICK_CONTEXT_SETTINGS = dict(help_option_names=["-h", "--help"])

# Subcommands that must work without a config file.
_NO_CONFIG_SUBCOMMANDS = ("version", "init")


@click.group(context_settings=CLICK_CONTEXT_SETTINGS)
@click.option("--debug", is_flag=True, default=False, help="Enable debug output")
@click.option("--quiet", is_flag=True, default=False, help="Suppress all non-essential output")
@click.option("--verbose", is_flag=True, default=False, help="Enable verbose output")
@click.option("--dry-run", is_flag=True, default=False, help="Run but do not do anything")
@click.option("--config-file", metavar="<PATH>", help=f"Specify the config file (default {constants.default_config_file_path})")
@click.pass_context
def main(context, debug, quiet, verbose, dry_run, config_file):
    options = CliOptions(debug, quiet, verbose, dry_run)
    d.opt = options
    if context.invoked_subcommand in _NO_CONFIG_SUBCOMMANDS:
        context.obj = config_file
        return
    cfg = config.get(config_file)
    provider = create_provider(cfg.provider_name, cfg.provider_config)
    # Runs however the command ends, so temporary credentials are always cleaned up.
    context.call_on_close(provider.close)
    context.obj = MainCmdCtx(cfg, provider)


def _installed_commit_hash():
    # When installed from a git URL (e.g. uv tool install git+https://...),
    # PEP 610 direct_url.json in the dist-info records the source commit.
    try:
        direct_url_text = metadata.distribution("bucket").read_text("direct_url.json")
        if direct_url_text:
            commit_id = json.loads(direct_url_text).get("vcs_info", {}).get("commit_id")
            if commit_id:
                return commit_id[:7]
    except Exception:
        pass
    return None


@main.command(help="Display version")
def version():
    try:
        version_file = os.path.join(os.path.dirname(__file__), "version.txt")
        with open(version_file) as f:
            version_string = f.read().strip()
    except FileNotFoundError:
        commit_hash = _installed_commit_hash()
        version_string = metadata.version("bucket") + "-" + (commit_hash if commit_hash else "unknown")
    output(version_string)


main.add_command(check.command, "check")
main.add_command(create.command, "create")
main.add_command(create_key.command, "create-key")
main.add_command(destroy.command, "destroy")
main.add_command(info.command, "info")
main.add_command(init.command, "init")
main.add_command(list.command, "list")
main.add_command(list_keys.command, "list-keys")
main.add_command(regions.command, "regions")
main.add_command(remove_cors.command, "remove-cors")
main.add_command(revoke_key.command, "revoke-key")
main.add_command(set_cors.command, "set-cors")


def _friendly_provider_error(e) -> str:
    """Turn a raw provider or S3 exception into a clear, actionable message."""
    detail = str(e).strip()
    lowered = detail.lower()
    auth_markers = (
        "unable to authenticate",
        "unauthorized",
        "(401)",
        "invalidaccesskeyid",
        "invalidclienttokenid",
        "signaturedoesnotmatch",
    )
    if any(marker in lowered for marker in auth_markers):
        return (
            "Error: the cloud provider rejected the request as unauthenticated.\n"
            "Check that the API token or key in your config file is correct and has not expired.\n"
            f"Details: {detail}"
        )
    if "(403)" in lowered or "forbidden" in lowered or "(accessdenied)" in lowered:
        return (
            "Error: the cloud provider refused the request.\n"
            "Check that your API token or key has the access 'bucket' needs (see the README), then run 'bucket check'.\n"
            f"Details: {detail}"
        )
    return f"Error: {detail}"


def cli():
    """Console-script entry point.

    Reports errors from the provider's API as a clear message instead of a
    traceback. Pass --debug to see the traceback.
    """
    from botocore.exceptions import BotoCoreError, ClientError

    try:
        main()
    except (ProviderError, BotoCoreError, ClientError) as e:
        if d.opt is not None and d.opt.debug:
            raise
        fatal_error(_friendly_provider_error(e))

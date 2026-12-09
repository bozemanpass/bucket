from pathlib import Path

import click

from bucket import config
from bucket.di import d
from bucket.log import fatal_error, info
from bucket.provider import ProviderError
from bucket.providers import KNOWN_PROVIDERS, create_provider

# What a first-time user needs to be told to get an API token, per provider.
_TOKEN_HELP = {
    "digital-ocean": (
        "bucket needs a DigitalOcean API token. To create one:\n"
        "  1. Log in at https://cloud.digitalocean.com\n"
        "  2. Go to API (left-hand menu, near the bottom), then Tokens, then Generate New Token\n"
        "  3. Give it a name (e.g. 'bucket'), choose an expiration, and choose either Full Access,\n"
        "     or Custom Scopes with the 'spaces_key' create, read and delete scopes\n"
        "  4. Copy the token: DigitalOcean shows it only once\n"
    ),
    "cloudflare": (
        "bucket needs a Cloudflare account API token. To create one:\n"
        "  1. Log in at https://dash.cloudflare.com. If you haven't used R2 before, open R2 Object Storage\n"
        "     (under Storage & databases) and follow the steps to enable it\n"
        "  2. Go to Manage Account, then Account API Tokens, then Create Token, then Create Custom Token\n"
        "     (not the R2 'Manage API tokens' page, and not the API Tokens page under My Profile)\n"
        "  3. Give it a name (e.g. 'bucket') and add these two permissions, both at the Account level:\n"
        "       Workers R2 Storage: Edit\n"
        "       Account API Tokens: Edit\n"
        "  4. Continue to summary, Create Token, and copy the token: Cloudflare shows it only once\n"
    ),
}
_TOKEN_KEY = {"digital-ocean": "access-token", "cloudflare": "api-token"}


@click.command(help="Create the config file, for first-time setup")
@click.option("--provider", type=click.Choice(KNOWN_PROVIDERS), help="Cloud provider (asked for if not given)")
@click.option("--access-token", metavar="<TOKEN>", help="API token (asked for if not given)")
@click.option("--region", "-r", metavar="<REGION>", help="Default region for new buckets (asked for if not given)")
@click.option("--force", is_flag=True, default=False, help="Overwrite an existing config file")
@click.option("--no-verify", is_flag=True, default=False, help="Don't check the token with the provider before saving it")
@click.pass_context
def command(context, provider, access_token, region, force, no_verify):
    config_file = context.obj
    config_path = config.resolve_config_file_path(config_file)
    if Path(config_path).exists() and not force:
        fatal_error(f"Error: config file {config_path} already exists. Use --force to replace it.")

    if not provider:
        if len(KNOWN_PROVIDERS) == 1:
            provider = KNOWN_PROVIDERS[0]
        else:
            provider = click.prompt("Cloud provider", type=click.Choice(KNOWN_PROVIDERS))

    if not access_token:
        info(_TOKEN_HELP[provider])
        access_token = click.prompt("API token", hide_input=True).strip()

    provider_config = {_TOKEN_KEY[provider]: access_token}
    storage = create_provider(provider, provider_config)
    regions = storage.list_regions()
    if not region:
        descriptions = storage.region_descriptions()
        if descriptions:
            info("Regions:")
            for r in regions:
                info(f"  {r:<6}  {descriptions.get(r, '')}")
        region = click.prompt(
            "Default region for new buckets (pick one near where the bucket will be used)",
            type=click.Choice(regions),
            default=regions[0],
        )
    elif not storage.validate_region(region):
        fatal_error(f"Error: unknown region '{region}'. Available regions: {', '.join(regions)}")
    provider_config["region"] = region

    if not no_verify:
        try:
            storage.check_auth()
        except ProviderError as e:
            fatal_error(f"Error: the API token was not accepted, so the config file was not written.\n{e}")
        info("API token accepted.")
        provider_config.update(storage.saved_config())

    if d.opt.dry_run:
        info(f"Dry run: would write config file {config_path}")
        return
    written = config.write_new(config_file, provider, provider_config)
    info(f"Wrote config file {written}")
    info("Next, create a bucket with: bucket create <bucket-name>")

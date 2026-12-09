from pathlib import Path

import click

from bucket import config
from bucket.di import d
from bucket.log import fatal_error, info
from bucket.provider import ProviderError
from bucket.providers import KNOWN_PROVIDERS, create_provider
from bucket.providers.aws import SETUP_SCRIPT as AWS_SETUP_SCRIPT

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
    "backblaze": (
        "bucket needs a Backblaze application key, which has two parts. To create one:\n"
        "  1. Log in at https://secure.backblaze.com/user_signin.htm\n"
        "  2. Under B2 Cloud Storage (left-hand menu), go to Application Keys, then Add a New Application Key\n"
        "     (not Generate New Master Application Key: the master key won't work)\n"
        "  3. Give it a name (e.g. 'bucket'), allow access to All buckets, and choose Read and Write.\n"
        "     Leave the other settings blank\n"
        "  4. Create New Key, and copy the keyID and the applicationKey: Backblaze shows the applicationKey only once\n"
    ),
    "aws": (
        "bucket needs an AWS access key, which has two parts. To create one:\n"
        "  1. Log in at https://console.aws.amazon.com\n"
        "  2. Open CloudShell, a command line in the browser: choose its icon (>_) in the bar at the top of the page\n"
        "  3. Copy the whole script below, from '(' to ')', paste it into CloudShell, and agree to the paste\n"
        "  4. Press Enter if it doesn't start by itself, and copy the two parts of the key: AWS shows the secret only once\n"
        "If CloudShell says your account is still being verified, which can take two days for a new account, the README\n"
        "explains how to do without it.\n"
        "The script makes a user named bucket-admin, whose key can manage S3 buckets and the keys for them, but nothing\n"
        "else in your AWS account.\n"
        f"\n{AWS_SETUP_SCRIPT}"
    ),
}
# The config key for the provider's secret, and what to call it when asking for it.
_TOKEN_KEY = {
    "digital-ocean": ("access-token", "API token"),
    "cloudflare": ("api-token", "API token"),
    "backblaze": ("application-key", "applicationKey"),
    "aws": ("secret-access-key", "Secret access key"),
}
# The same, for providers whose secret comes with an ID.
_KEY_ID_KEY = {"backblaze": ("key-id", "keyID"), "aws": ("access-key-id", "Access key ID")}


@click.command(help="Create the config file, for first-time setup")
@click.option("--provider", type=click.Choice(KNOWN_PROVIDERS), help="Cloud provider (asked for if not given)")
@click.option(
    "--access-token", metavar="<TOKEN>", help="API token, or the secret part of a Backblaze or AWS key (asked for if not given)"
)
@click.option("--key-id", metavar="<ID>", help="ID of the Backblaze or AWS key (asked for if not given)")
@click.option("--region", "-r", metavar="<REGION>", help="Default region for new buckets (asked for if not given)")
@click.option("--force", is_flag=True, default=False, help="Overwrite an existing config file")
@click.option("--no-verify", is_flag=True, default=False, help="Don't check the token with the provider before saving it")
@click.pass_context
def command(context, provider, access_token, key_id, region, force, no_verify):
    config_file = context.obj
    config_path = config.resolve_config_file_path(config_file)
    if Path(config_path).exists() and not force:
        fatal_error(f"Error: config file {config_path} already exists. Use --force to replace it.")

    if not provider:
        if len(KNOWN_PROVIDERS) == 1:
            provider = KNOWN_PROVIDERS[0]
        else:
            provider = click.prompt("Cloud provider", type=click.Choice(KNOWN_PROVIDERS))

    if key_id and provider not in _KEY_ID_KEY:
        fatal_error(f"Error: --key-id doesn't apply to {provider}")

    if not access_token or (provider in _KEY_ID_KEY and not key_id):
        info(_TOKEN_HELP[provider])
    provider_config = {}
    if provider in _KEY_ID_KEY:
        config_key, prompt = _KEY_ID_KEY[provider]
        provider_config[config_key] = key_id or click.prompt(prompt).strip()
    config_key, prompt = _TOKEN_KEY[provider]
    provider_config[config_key] = access_token or click.prompt(prompt, hide_input=True).strip()

    storage = create_provider(provider, provider_config)
    if not no_verify:
        try:
            storage.check_auth()
        except ProviderError as e:
            fatal_error(f"Error: the {prompt} was not accepted, so the config file was not written.\n{e}")
        info(f"{prompt} accepted.")

    regions = storage.list_regions()
    if not region and len(regions) == 1:
        region = regions[0]
        info(f"Region: {region} (the only one your account can use)")
    elif not region:
        descriptions = storage.region_descriptions()
        if descriptions:
            info("Regions:")
            width = max(len(r) for r in regions)
            for r in regions:
                info(f"  {r:<{width}}  {descriptions.get(r, '')}")
        region = click.prompt(
            "Default region for new buckets (pick one near where the bucket will be used)",
            type=click.Choice(regions),
            default=regions[0],
        )
    elif not storage.validate_region(region):
        fatal_error(f"Error: unknown region '{region}'. Available regions: {', '.join(regions)}")
    provider_config["region"] = region

    if not no_verify:
        provider_config.update(storage.saved_config())

    if d.opt.dry_run:
        info(f"Dry run: would write config file {config_path}")
        return
    written = config.write_new(config_file, provider, provider_config)
    info(f"Wrote config file {written}")
    info("Next, create a bucket with: bucket create <bucket-name>")

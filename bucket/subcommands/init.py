import os
from pathlib import Path

import click

from bucket import config
from bucket.di import d
from bucket.log import fatal_error, info
from bucket.provider import ProviderError
from bucket.providers import KNOWN_PROVIDERS, create_provider
from bucket.providers.aws import SETUP_SCRIPT as AWS_SETUP_SCRIPT
from bucket.providers.gcp import SETUP_SCRIPT as GCP_SETUP_SCRIPT
from bucket.providers.gcp import load_key_file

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
    "gcp": (
        "bucket needs a Google Cloud key file. To create one:\n"
        "  1. Log in at https://console.cloud.google.com, and make a project just for buckets (choose the project's name\n"
        "     at the top of the page, then New project). Make sure it is linked to a billing account\n"
        "  2. With the new project selected, open Cloud Shell, a command line in the browser: choose its icon (>_) at\n"
        "     the top of the page\n"
        "  3. Copy the whole script below, from '(' to ')', paste it into Cloud Shell, press Enter if it doesn't start by\n"
        "     itself, and choose Authorize if asked\n"
        "  4. Check that it names the right project, and save the file it offers to download, bucket-key.json\n"
        "The script makes a service account named bucket-admin, whose key can manage the project's storage, and make and\n"
        "delete service accounts in the project, but nothing else.\n"
        f"\n{GCP_SETUP_SCRIPT}"
    ),
}
# The config key for the provider's secret, and what to call it when asking for it.
_TOKEN_KEY = {
    "digital-ocean": ("access-token", "API token"),
    "cloudflare": ("api-token", "API token"),
    "backblaze": ("application-key", "applicationKey"),
    "aws": ("secret-access-key", "Secret access key"),
    "gcp": ("credentials-file", "Key file"),
}
# The same, for providers whose secret comes with an ID.
_KEY_ID_KEY = {"backblaze": ("key-id", "keyID"), "aws": ("access-key-id", "Access key ID")}


def _save_key_file(path, config_dir: Path, dry_run) -> str:
    """Copy a GCP key file from wherever it was downloaded to the config file's directory, readable only by
    its owner, and return the copy's path."""
    source = Path(path).expanduser()
    key = load_key_file(source)
    # Named after the key, as Google does, so it can't replace the file for another key.
    target = config_dir.absolute() / f"{key.get('project_id')}-{str(key.get('private_key_id'))[:12]}.json"
    if dry_run or (target.exists() and target.samefile(source)):
        return str(target)
    config_dir.mkdir(parents=True, exist_ok=True)
    fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(source.read_text())
    os.chmod(target, 0o600)
    info(f"Copied the key file to {target}. You can delete {source}")
    return str(target)


@click.command(help="Create the config file, for first-time setup")
@click.option("--provider", type=click.Choice(KNOWN_PROVIDERS), help="Cloud provider (asked for if not given)")
@click.option(
    "--access-token", metavar="<TOKEN>", help="API token, or the secret part of a Backblaze or AWS key (asked for if not given)"
)
@click.option("--key-id", metavar="<ID>", help="ID of the Backblaze or AWS key (asked for if not given)")
@click.option("--credentials-file", metavar="<PATH>", help="GCP key file (asked for if not given)")
@click.option("--region", "-r", metavar="<REGION>", help="Default region for new buckets (asked for if not given)")
@click.option("--force", is_flag=True, default=False, help="Overwrite an existing config file")
@click.option("--no-verify", is_flag=True, default=False, help="Don't check the token with the provider before saving it")
@click.pass_context
def command(context, provider, access_token, key_id, credentials_file, region, force, no_verify):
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
    uses_file = provider == "gcp"
    if credentials_file and not uses_file:
        fatal_error(f"Error: --credentials-file doesn't apply to {provider}")
    if access_token and uses_file:
        fatal_error(f"Error: --access-token doesn't apply to {provider}: use --credentials-file")

    if not (credentials_file if uses_file else access_token) or (provider in _KEY_ID_KEY and not key_id):
        info(_TOKEN_HELP[provider])
    provider_config = {}
    if provider in _KEY_ID_KEY:
        config_key, prompt = _KEY_ID_KEY[provider]
        provider_config[config_key] = key_id or click.prompt(prompt).strip()
    config_key, prompt = _TOKEN_KEY[provider]
    if uses_file:
        # A path dragged into a terminal can arrive in quotes.
        provider_config[config_key] = credentials_file or click.prompt("Path to the key file").strip().strip("'\"")
    else:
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
    if uses_file:
        provider_config[config_key] = _save_key_file(provider_config[config_key], Path(config_path).parent, d.opt.dry_run)

    if d.opt.dry_run:
        info(f"Dry run: would write config file {config_path}")
        return
    written = config.write_new(config_file, provider, provider_config)
    info(f"Wrote config file {written}")
    info("Next, create a bucket with: bucket create <bucket-name>")

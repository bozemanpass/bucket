import click

from bucket.provider import ProviderError
from bucket.types import MainCmdCtx


@click.command(help="Check the config file and API token against the provider")
@click.pass_context
def command(context):
    command_context: MainCmdCtx = context.obj
    provider = command_context.provider
    cfg = command_context.config
    all_passed = True

    def report(check_name, passed, detail=""):
        nonlocal all_passed
        if not passed:
            all_passed = False
        msg = f"  {'PASS' if passed else 'FAIL'}: {check_name}"
        if detail:
            msg += f" ({detail})"
        click.echo(msg)

    click.echo(f"Checking config for provider: {provider.provider_name}")

    try:
        provider.check_auth()
        report("API token", True)
    except ProviderError as e:
        report("API token", False, str(e))
        click.echo("\nThe API token was not accepted, skipping remaining checks.")
        raise SystemExit(1)

    # After the token check, because some providers have to log in to know their regions.
    report("Default region", provider.validate_region(cfg.region), cfg.region)

    # Listing buckets exercises the whole path: issuing a temporary key and using it over S3.
    try:
        buckets = provider.list_buckets()
        owned = provider.owned_bucket_names()
        created = sum(1 for b in buckets if b.name in owned)
        report("Bucket access", True, f"{len(buckets)} bucket(s) in account, {created} created by bucket")
    except Exception as e:
        report("Bucket access", False, str(e))

    if all_passed:
        click.echo("\nAll checks passed.")
    else:
        click.echo("\nSome checks failed.")
        raise SystemExit(1)

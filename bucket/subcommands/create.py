import json

import click

from bucket.di import d
from bucket.log import fatal_error, info
from bucket.provider import KEY_PERMISSIONS, PERMISSION_READWRITE, BucketExistsError
from bucket.types import MainCmdCtx
from bucket.util import bucket_to_json_obj, check_key_name, check_label, cors_rules_from_options, key_name, print_credentials


@click.command(help="Create a bucket, and an access key that can use only that bucket")
@click.option("--region", "-r", metavar="<REGION>", help="Region for the bucket (default: from config)")
@click.option(
    "--permission",
    type=click.Choice(KEY_PERMISSIONS),
    default=PERMISSION_READWRITE,
    show_default=True,
    help="What the access key may do",
)
@click.option("--key-label", metavar="<LABEL>", default="app", show_default=True, help="Label included in the access key's name")
@click.option("--no-key", is_flag=True, default=False, help="Create only the bucket, without an access key")
@click.option("--cors", "cors_name", metavar="<NAME>", help="Apply the named CORS configuration from the config file")
@click.option(
    "--cors-allow-all", is_flag=True, default=False, help="Allow browser requests from any origin, with any method and header"
)
@click.option(
    "--output", "-o", type=click.Choice(["text", "json", "env"]), default="text", help="Output format for the credentials"
)
@click.argument("name")
@click.pass_context
def command(context, region, permission, key_label, no_key, cors_name, cors_allow_all, output, name):
    command_context: MainCmdCtx = context.obj
    provider = command_context.provider
    output_format = output
    region = region or command_context.config.region

    problem = provider.validate_bucket_name(name)
    if problem:
        fatal_error(f'Error: invalid bucket name "{name}". {problem}')
    check_label(key_label)
    if not no_key:
        # Checked before creating anything, or the bucket would be left without its key.
        check_key_name(provider, key_name(name, key_label))
    # Read the CORS configuration before creating anything, so a mistake in it stops the command early.
    cors_rules = cors_rules_from_options(command_context.config, cors_name, cors_allow_all)
    if not provider.validate_region(region):
        fatal_error(f"Error: unknown region '{region}'. Available regions: {', '.join(provider.list_regions())}")

    existing = provider.list_buckets()
    if any(b.name == name for b in existing):
        fatal_error(f'Error: you already have a bucket named "{name}"')
    if not existing:
        notice = provider.first_bucket_notice()
        if notice and not d.opt.quiet:
            info(notice)

    if d.opt.dry_run:
        info(f'Dry run: would create bucket "{name}" in {region}')
        if cors_rules:
            info(f'Dry run: would set {len(cors_rules)} CORS rule(s) on bucket "{name}"')
        if not no_key:
            info(f'Dry run: would create {permission} access key "{key_name(name, key_label)}"')
        return

    try:
        bucket = provider.create_bucket(name, region)
    except BucketExistsError as e:
        fatal_error(f"Error: {e}")
    try:
        provider.mark_owned(bucket)
    except Exception:
        info(f'Error: bucket "{name}" was created, but could not be marked as created by this tool.')
        info(f"To remove it, run: bucket destroy --all {name}")
        raise
    if not d.opt.quiet:
        info(f'Created bucket "{name}" in {region}')
    if cors_rules:
        try:
            provider.set_cors(bucket, cors_rules)
        except Exception:
            info(f'Error: bucket "{name}" was created, but its CORS configuration could not be set.')
            info(f"To try again, run: bucket set-cors {name} {cors_name or '--allow-all'}")
            raise
        if not d.opt.quiet:
            info(f'Set CORS configuration on bucket "{name}"')

    if no_key:
        if output_format == "json":
            click.echo(json.dumps(bucket_to_json_obj(provider, bucket), indent=2))
        return

    key = provider.create_key(key_name(name, key_label), bucket, permission)
    if not d.opt.quiet and output_format == "text":
        click.echo("")
    print_credentials(provider, bucket, key, output_format)

import click

from bucket.di import d
from bucket.log import info
from bucket.provider import KEY_PERMISSIONS, PERMISSION_READWRITE
from bucket.types import MainCmdCtx
from bucket.util import check_key_name, check_label, find_bucket, key_name, print_credentials


@click.command(help="Issue a new access key for a bucket")
@click.option(
    "--permission",
    type=click.Choice(KEY_PERMISSIONS),
    default=PERMISSION_READWRITE,
    show_default=True,
    help="What the access key may do",
)
@click.option("--key-label", metavar="<LABEL>", default="app", show_default=True, help="Label included in the access key's name")
@click.option(
    "--output", "-o", type=click.Choice(["text", "json", "env"]), default="text", help="Output format for the credentials"
)
@click.argument("bucket-name")
@click.pass_context
def command(context, permission, key_label, output, bucket_name):
    command_context: MainCmdCtx = context.obj
    provider = command_context.provider
    check_label(key_label)
    bucket = find_bucket(provider, bucket_name)
    name = key_name(bucket.name, key_label)
    check_key_name(provider, name)
    if d.opt.dry_run:
        info(f'Dry run: would create {permission} access key "{name}" for bucket "{bucket.name}"')
        return
    key = provider.create_key(name, bucket, permission)
    print_credentials(provider, bucket, key, output)

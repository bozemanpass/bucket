import click

from bucket.di import d
from bucket.log import fatal_error, info
from bucket.types import MainCmdCtx
from bucket.util import find_bucket


@click.command(help="Remove a bucket's CORS configuration")
@click.option("--all", is_flag=True, default=False, help="Allow changing buckets not created by this tool")
@click.argument("bucket-name")
@click.pass_context
def command(context, all, bucket_name):
    command_context: MainCmdCtx = context.obj
    provider = command_context.provider

    bucket = find_bucket(provider, bucket_name)
    if not all and bucket.name not in provider.owned_bucket_names():
        fatal_error(f'Error: cannot change bucket "{bucket.name}": it was not created by this tool (use --all to override)')

    if d.opt.dry_run:
        info(f'Dry run: would remove the CORS configuration of bucket "{bucket.name}"')
        return
    provider.delete_cors(bucket)
    if not d.opt.quiet:
        info(f'Removed CORS configuration from bucket "{bucket.name}"')

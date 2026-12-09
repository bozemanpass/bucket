import click

from bucket.di import d
from bucket.log import fatal_error, info
from bucket.types import MainCmdCtx
from bucket.util import cors_rules_from_options, find_bucket, format_cors_rule


@click.command(help="Set a bucket's CORS configuration, replacing any it has")
@click.option("--allow-all", is_flag=True, default=False, help="Allow browser requests from any origin, with any method and header")
@click.option("--all", is_flag=True, default=False, help="Allow changing buckets not created by this tool")
@click.argument("bucket-name")
@click.argument("cors-name", required=False)
@click.pass_context
def command(context, allow_all, all, bucket_name, cors_name):
    command_context: MainCmdCtx = context.obj
    provider = command_context.provider

    rules = cors_rules_from_options(command_context.config, cors_name, allow_all)
    if rules is None:
        fatal_error("Error: give the name of a CORS configuration from the config file, or --allow-all")
    bucket = find_bucket(provider, bucket_name)
    if not all and bucket.name not in provider.owned_bucket_names():
        fatal_error(f'Error: cannot change bucket "{bucket.name}": it was not created by this tool (use --all to override)')

    if d.opt.dry_run:
        info(f'Dry run: would set the CORS configuration of bucket "{bucket.name}" to:')
        for rule in rules:
            info(f"  {format_cors_rule(rule)}")
        return
    provider.set_cors(bucket, rules)
    if not d.opt.quiet:
        info(f'Set CORS configuration on bucket "{bucket.name}"')

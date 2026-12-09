import json

import click

from bucket.di import d
from bucket.log import info
from bucket.types import MainCmdCtx
from bucket.util import bucket_to_json_obj


@click.command(help="List buckets")
@click.option("--region", "-r", metavar="<REGION>", help="Only buckets in this region")
@click.option("--all", is_flag=True, default=False, help="Include buckets not created by this tool")
@click.option("--output", "-o", type=click.Choice(["text", "json"]), default="text", help="Output format")
@click.option("--quiet", "-q", is_flag=True, default=False, help="Only display bucket names")
@click.pass_context
def command(context, region, all, output, quiet):
    command_context: MainCmdCtx = context.obj
    provider = command_context.provider
    output_format = output

    owned = provider.owned_bucket_names()
    buckets = [(b, b.name in owned) for b in provider.list_buckets()]
    if region:
        buckets = [(b, m) for b, m in buckets if b.region == region]
    hidden = 0
    if not all:
        hidden = sum(1 for _, m in buckets if not m)
        buckets = [(b, m) for b, m in buckets if m]

    if output_format == "json":
        click.echo(json.dumps([bucket_to_json_obj(provider, b, managed=m) for b, m in buckets]))
    elif quiet:
        for b, _ in buckets:
            click.echo(b.name)
    else:
        for b, managed in buckets:
            suffix = "" if managed else "  (not created by bucket)"
            click.echo(f"{b.name} ({b.region}): {provider.endpoint_url(b.region)}{suffix}")

    # An empty list looks like a failure when the account does have buckets, so say why.
    if hidden and not buckets and not d.opt.quiet:
        info(f"No buckets created by bucket. {hidden} other bucket(s) in the account: use --all to list them.")

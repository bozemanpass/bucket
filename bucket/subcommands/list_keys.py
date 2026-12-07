import json

import click

from bucket.types import MainCmdCtx
from bucket.util import key_to_json_obj


@click.command(help="List access keys")
@click.option("--all", is_flag=True, default=False, help="Include keys not created by this tool")
@click.option("--output", "-o", type=click.Choice(["text", "json"]), default="text", help="Output format")
@click.option("--quiet", "-q", is_flag=True, default=False, help="Only display access key IDs")
@click.argument("bucket-name", required=False)
@click.pass_context
def command(context, all, output, quiet, bucket_name):
    command_context: MainCmdCtx = context.obj
    provider = command_context.provider

    keys = [k for k in provider.list_keys(bucket_name) if not k.is_temporary()]
    if not all:
        keys = [k for k in keys if k.is_tool_key()]

    if output == "json":
        click.echo(json.dumps([key_to_json_obj(k) for k in keys]))
    elif quiet:
        for k in keys:
            click.echo(k.access_key)
    else:
        for k in keys:
            grants = ", ".join(f"{g.bucket or '*'}:{g.permission}" for g in k.grants) or "no grants"
            click.echo(f"{k.access_key}  {k.name}  [{grants}]")

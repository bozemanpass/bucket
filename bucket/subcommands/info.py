import json

import click


from bucket.types import MainCmdCtx
from bucket.util import bucket_to_json_obj, find_bucket, format_size, is_tool_bucket, key_permission, key_to_json_obj


@click.command(help="Show details of a bucket and its access keys")
@click.option("--output", "-o", type=click.Choice(["text", "json"]), default="text", help="Output format")
@click.argument("name")
@click.pass_context
def command(context, output, name):
    command_context: MainCmdCtx = context.obj
    provider = command_context.provider
    output_format = output

    bucket = find_bucket(provider, name)
    keys = provider.list_keys(bucket.name)
    usage = provider.bucket_usage(bucket)

    if output_format == "json":
        obj = bucket_to_json_obj(provider, bucket, managed=is_tool_bucket(bucket.name, keys))
        obj["objects"] = usage.objects
        obj["size_bytes"] = usage.size_bytes
        obj["keys"] = [key_to_json_obj(k) for k in keys]
        click.echo(json.dumps(obj, indent=2))
        return

    click.echo(f"Bucket:    {bucket.name}")
    click.echo(f"Region:    {bucket.region}")
    click.echo(f"Endpoint:  {provider.endpoint_url(bucket.region)}")
    if bucket.created:
        click.echo(f"Created:   {bucket.created}")
    click.echo(f"Objects:   {usage.objects}")
    click.echo(f"Size:      {format_size(usage.size_bytes)}")
    if keys:
        click.echo("Access keys:")
        for k in keys:
            click.echo(f"  {k.access_key}  {key_permission(k, bucket.name):<9}  {k.name}")
    else:
        click.echo("Access keys: none limited to this bucket")

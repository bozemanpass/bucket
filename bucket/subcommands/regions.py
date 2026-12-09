import click

from bucket.types import MainCmdCtx


@click.command(help="List regions where buckets can be created")
@click.pass_context
def command(context):
    command_context: MainCmdCtx = context.obj
    provider = command_context.provider
    default = command_context.config.region
    descriptions = provider.region_descriptions()
    regions = provider.list_regions()
    width = max(len(r) for r in regions)
    for region in regions:
        line = region
        if descriptions.get(region):
            line = f"{region:<{width}}  {descriptions[region]}"
        click.echo(f"{line}{'  (default)' if region == default else ''}")

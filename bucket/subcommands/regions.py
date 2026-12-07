import click

from bucket.types import MainCmdCtx


@click.command(help="List regions where buckets can be created")
@click.pass_context
def command(context):
    command_context: MainCmdCtx = context.obj
    default = command_context.config.region
    for region in command_context.provider.list_regions():
        click.echo(f"{region}{'  (default)' if region == default else ''}")

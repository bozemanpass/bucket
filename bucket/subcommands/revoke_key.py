import click

from bucket.di import d
from bucket.log import fatal_error, info
from bucket.types import MainCmdCtx
from bucket.util import confirm_destructive


@click.command(help="Revoke (delete) one or more access keys")
@click.option("--confirm/--no-confirm", default=True, help="Ask for confirmation first")
@click.option("--all", is_flag=True, default=False, help="Allow revoking keys not created by this tool")
@click.argument("access-keys", nargs=-1, required=True)
@click.pass_context
def command(context, confirm, all, access_keys):
    command_context: MainCmdCtx = context.obj
    provider = command_context.provider

    known = {k.access_key: k for k in provider.list_keys()}
    for access_key in access_keys:
        key = known.get(access_key)
        if key is None:
            fatal_error(f"Error: no access key {access_key} found")
        if not all and not key.is_tool_key():
            fatal_error(f"Error: cannot revoke access key {access_key} ({key.name}): it was not created by this tool (use --all)")
        if d.opt.dry_run:
            info(f"Dry run: would revoke access key {access_key} ({key.name})")
            continue
        if confirm:
            confirm_destructive(f"REVOKE access key {access_key} ({key.name}); anything using it will lose access")
        provider.delete_key(access_key)
        if not d.opt.quiet:
            info(f"Revoked access key {access_key} ({key.name})")

import click

from bucket.di import d
from bucket.log import fatal_error, info
from bucket.provider import BucketNotEmptyError
from bucket.types import MainCmdCtx
from bucket.util import confirm_destructive, find_bucket


@click.command(help="Destroy one or more buckets, and revoke their access keys")
@click.option("--confirm/--no-confirm", default=True, help="Ask for confirmation first")
@click.option("--force", is_flag=True, default=False, help="Also delete everything stored in the bucket")
@click.option("--all", is_flag=True, default=False, help="Allow destroying buckets not created by this tool")
@click.argument("names", nargs=-1, required=True)
@click.pass_context
def command(context, confirm, force, all, names):
    command_context: MainCmdCtx = context.obj
    provider = command_context.provider

    owned = provider.owned_bucket_names()
    for name in names:
        bucket = find_bucket(provider, name)
        keys = provider.list_keys(bucket.name)
        if not all and bucket.name not in owned:
            fatal_error(f'Error: cannot destroy bucket "{name}": it was not created by this tool (use --all to override)')
        # Keys granted only on this bucket are useless once it is gone. Keys that also
        # cover other buckets are left alone.
        doomed_keys = [k for k in keys if set(k.buckets()) == {bucket.name}]

        if d.opt.dry_run:
            info(f'Dry run: would destroy bucket "{name}"{" and everything in it" if force else ""}')
            for k in doomed_keys:
                info(f"Dry run: would revoke access key {k.access_key} ({k.name})")
            continue

        if confirm:
            what = f'DELETE bucket "{name}" ({bucket.region})'
            if force:
                what += " AND EVERYTHING STORED IN IT"
            confirm_destructive(what)

        try:
            provider.delete_bucket(bucket, delete_contents=force)
        except BucketNotEmptyError:
            fatal_error(f'Error: bucket "{name}" is not empty. Use --force to delete it along with everything stored in it.')
        if not d.opt.quiet:
            info(f'Destroyed bucket "{name}"')

        for k in doomed_keys:
            provider.delete_key(k.access_key)
            if not d.opt.quiet:
                info(f"Revoked access key {k.access_key} ({k.name})")
        provider.unmark_owned(bucket.name)

# bucket
CLI utility to create and manage object storage (S3) buckets

`bucket` is for people who need an S3-compatible storage bucket, for example because an application they run wants somewhere to put its backups, but who aren't experts in S3 or in the cloud provider's console. One command creates the bucket and an access key that can use only that bucket, and prints the settings to enter into the application.

Supports [DigitalOcean Spaces](https://www.digitalocean.com/products/spaces). It is a sibling of [machine](https://github.com/stirlingbridge/machine), which does the same job for virtual machines.

## Quick start

1. Make a [DigitalOcean](https://www.digitalocean.com/) account and add a payment method.
2. Create an API token: in the DigitalOcean control panel, go to **API**, then **Tokens**, then **Generate New Token**. Choose **Full Access**, or **Custom Scopes** with all of the `spaces_key` scopes. Copy the token.
3. Install `bucket` (see [Install](#install)), then run:
   ```
   bucket init
   ```
   Paste the token when asked, and pick the region nearest to where the bucket will be used.
4. Create a bucket:
   ```
   bucket create my-app-backups
   ```
   This prints the endpoint, region, bucket name, access key and secret key to enter into your application. **The secret key is shown only once.**

DigitalOcean bills Spaces as a monthly subscription that starts with your first bucket; see their [pricing page](https://www.digitalocean.com/pricing/spaces-object-storage).

## Install

Install directly from the GitHub repository using [uv](https://docs.astral.sh/uv/):
```
uv tool install git+https://github.com/bozemanpass/bucket.git
```

Update to the latest version with:
```
uv tool upgrade bucket
```

Alternatively, download the `bucket` binary from the [releases page](https://github.com/bozemanpass/bucket/releases), make it executable, and place it on your PATH:
```
chmod +x bucket
sudo mv bucket /usr/local/bin/
```

## Usage

### Config File

Settings are in `~/.config/bucket/config.yml`, which `bucket init` creates (readable only by you, since it holds the API token). You can also write it by hand:

```yaml
digital-ocean:
    access-token: dop_v1_xxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx
    region: nyc3
```

| Key | Required | Description |
|-----|----------|-------------|
| `access-token` | Yes | DigitalOcean API token, with Full Access or all of the `spaces_key` scopes |
| `region` | Yes | Default region for new buckets (see `bucket regions`) |

If more than one provider section is present, add a `provider:` key to select one.

Config values support environment variable substitution, as in `machine`: `${VAR}` substitutes the variable (and fails if it isn't set), `${VAR:-default}` falls back to a default. For example, `access-token: ${DO_API_TOKEN}` keeps the token out of the file.

### Global Options
```
Options:
  --debug               Enable debug output
  --quiet               Suppress all non-essential output
  --verbose             Enable verbose output
  --dry-run             Run but do not do anything
  --config-file <PATH>  Specify the config file (default ~/.config/bucket/config.yml)
  -h, --help            Show this message and exit.
```

### Commands

| Command | Description |
|---------|-------------|
| `init` | Create the config file: asks for the API token and default region, and checks the token works |
| `create <name>` | Create a bucket and an access key that can use only that bucket, and print the settings an application needs |
| `list` | List buckets |
| `info <name>` | Show a bucket's region, endpoint, size, object count and access keys |
| `destroy <name>...` | Destroy buckets and revoke their access keys |
| `create-key <bucket>` | Issue another access key for a bucket, e.g. to replace a lost one or to give read-only access |
| `list-keys [bucket]` | List access keys |
| `revoke-key <access-key>...` | Revoke access keys |
| `regions` | List regions where buckets can be created |
| `check` | Check the config file and API token |
| `version` | Display version |

Run `bucket <command> --help` for each command's options. Commands that print data accept `--output json` (`-o json`). `create` and `create-key` also accept `-o env`, which prints the credentials as `AWS_*` environment variable settings.

#### Access keys

`create` issues a key with `readwrite` access to the new bucket only, so the application can't touch any other bucket in the account. Use `--permission read` for a read-only key, `--key-label` to tell several keys for one bucket apart, or `--no-key` to create just the bucket.

Providers show a key's secret only when the key is created. If it is lost, make a new key with `create-key` and revoke the old one with `revoke-key`.

#### Destroying buckets

`destroy` asks you to type `YES` first (skip that with `--no-confirm`). It refuses to destroy a bucket that still holds data unless you pass `--force`, which deletes everything in the bucket. When the bucket is gone, the access keys that could use only that bucket are revoked.

### What counts as created by this tool

Every key `bucket` issues has a name starting with `bucket-cli-`, and a bucket counts as created by `bucket` if it has such a key. By default `list`, `list-keys`, `destroy` and `revoke-key` only deal with those; pass `--all` to include everything else in the account.

### How it works on DigitalOcean

On DigitalOcean, access keys are managed through the DigitalOcean API with your API token, but buckets can only be created and deleted through the S3 API, which needs a Spaces access key. So, when a command needs the S3 API, `bucket` issues a temporary full-access Spaces key (named `bucket-cli-tmp-...`), uses it, and deletes it when the command ends. New keys take a few seconds to start working, so those commands spend a moment waiting. If a run is killed before it can clean up, the next run deletes any temporary keys more than an hour old.

## Development

This project uses [uv](https://docs.astral.sh/uv/) for dependency management and builds.

```
uv sync                     # Install dependencies (creates .venv)
uv run bucket --help        # Run the CLI
uv run pytest tests/        # Run tests
./sh/lint.sh [--fix]        # Lint and format check (ruff)
./sh/build-package.sh       # Build build/bucket, a single-file shiv executable
```

# bucket
CLI utility to create and manage object storage (S3) buckets

`bucket` is for people who need an S3-compatible storage bucket, for example because an application they run wants somewhere to put its backups, but who aren't experts in S3 or in the cloud provider's console. One command creates the bucket and an access key that can use only that bucket, and prints the settings to enter into the application.

Supports [DigitalOcean Spaces](https://www.digitalocean.com/products/spaces), [Cloudflare R2](https://www.cloudflare.com/developer-platform/products/r2/) and [Backblaze B2](https://www.backblaze.com/cloud-storage). It is a sibling of [machine](https://github.com/stirlingbridge/machine), which does the same job for virtual machines.

## Quick start

The steps below use DigitalOcean. For the others, see [Quick start on Cloudflare](#quick-start-on-cloudflare) and [Quick start on Backblaze](#quick-start-on-backblaze).

1. Make a [DigitalOcean](https://www.digitalocean.com/) account and add a payment method.
2. Create an API token: in the DigitalOcean control panel, go to **API**, then **Tokens**, then **Generate New Token**. Choose **Full Access**, or **Custom Scopes** with the `spaces_key` create, read and delete scopes. Copy the token.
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

### Quick start on Cloudflare

1. Make a [Cloudflare](https://dash.cloudflare.com/sign-up) account. In the dashboard, open **R2 Object Storage** (under **Storage & databases**) and follow the steps to enable R2, which asks for a payment method even though there is a free allowance.
2. Create an account API token. Cloudflare has several pages for making tokens, and only this one gives a token `bucket` can use:
   - go to **Manage Account**, then **Account API Tokens**, then **Create Token**, then **Create Custom Token** (not the **Manage API tokens** page inside R2, and not **API Tokens** under **My Profile**);
   - give it a name, such as `bucket`, and add two permissions, both at the **Account** level: **Workers R2 Storage: Edit** and **Account API Tokens: Edit**;
   - choose **Continue to summary**, then **Create Token**, and copy the token.
3. Run:
   ```
   bucket init --provider cloudflare
   ```
   Paste the token when asked, and pick the region nearest to where the bucket will be used.
4. Create a bucket with `bucket create my-app-backups`, as on DigitalOcean.

Cloudflare bills R2 by use: storage and requests beyond a monthly free allowance, with no charge for downloads. See their [pricing page](https://developers.cloudflare.com/r2/pricing/).

### Quick start on Backblaze

1. Make a [Backblaze](https://www.backblaze.com/sign-up/cloud-storage) account for B2 Cloud Storage. Choose the data region with care: all the account's buckets will be there, and it can't be changed later.
2. Create an application key: in the web console, under **B2 Cloud Storage**, go to **Application Keys**, then **Add a New Application Key** (not **Generate New Master Application Key**: the master key won't work). Give it a name, such as `bucket`, allow access to **All** buckets, choose **Read and Write**, and leave the other settings blank. Choose **Create New Key**, and copy both the **keyID** and the **applicationKey**.

   Keep this key safe. Although the console calls it "Read and Write", it can also make and delete other keys, so it controls everything in your B2 account.
3. Run:
   ```
   bucket init --provider backblaze
   ```
   Paste the keyID and the applicationKey when asked. The region is filled in for you.
4. Create a bucket with `bucket create my-app-backups`, as on DigitalOcean. Backblaze bucket names are shared by all its customers, so you may need a more distinctive name.

Backblaze bills B2 by use: storage beyond a free allowance, and downloads beyond three times the amount you store. See their [pricing page](https://www.backblaze.com/cloud-storage/pricing).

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

Settings are in `~/.config/bucket/config.yml`, which `bucket init` creates (readable only by you, since it holds the API token). You can also write it by hand. For DigitalOcean:

```yaml
digital-ocean:
    access-token: dop_v1_xxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx
    region: nyc3
```

| Key | Required | Description |
|-----|----------|-------------|
| `access-token` | Yes | DigitalOcean API token, with Full Access or the `spaces_key` create, read and delete scopes |
| `region` | Yes | Default region for new buckets (see `bucket regions`) |

For Cloudflare:

```yaml
cloudflare:
    api-token: cfat_xxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx
    account-id: 0123456789abcdef0123456789abcdef
    region: enam
```

| Key | Required | Description |
|-----|----------|-------------|
| `api-token` | Yes | Cloudflare account API token with the **Workers R2 Storage: Edit** and **Account API Tokens: Edit** permissions (see [Quick start on Cloudflare](#quick-start-on-cloudflare)) |
| `account-id` | No | The Cloudflare account to use. `init` fills it in; it is only needed if the token can use more than one account |
| `region` | Yes | Default location for new buckets: `wnam`, `enam`, `weur`, `eeur`, `apac` or `oc` (see `bucket regions`) |

For Backblaze:

```yaml
backblaze:
    key-id: "0040123456789ab0000000001"
    application-key: K004xxxxxxxxxxxxxxxxxxxxxxxxxxx
    region: us-west-004
```

| Key | Required | Description |
|-----|----------|-------------|
| `key-id` | Yes | The keyID of a Backblaze application key with **Read and Write** access to **All** buckets (see [Quick start on Backblaze](#quick-start-on-backblaze)). Put it in quotes, because YAML can mistake it for a number |
| `application-key` | Yes | The applicationKey that goes with it |
| `region` | Yes | Your account's region, which `init` fills in. It is also part of the endpoint the web console shows for each bucket, `s3.<region>.backblazeb2.com` |

If more than one provider section is present, add a `provider:` key to select one.

The optional `cors:` section holds named CORS configurations (see [CORS](#cors)).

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
| `init` | Create the config file: asks for the API token or key and the default region, and checks the token works |
| `create <name>` | Create a bucket and an access key that can use only that bucket, and print the settings an application needs |
| `list` | List buckets |
| `info <name>` | Show a bucket's region, endpoint, size, object count, CORS rules and access keys |
| `destroy <name>...` | Destroy buckets and revoke their access keys |
| `create-key <bucket>` | Issue another access key for a bucket, e.g. to replace a lost one or to give read-only access |
| `list-keys [bucket]` | List access keys |
| `revoke-key <access-key>...` | Revoke access keys |
| `set-cors <bucket> [name]` | Set a bucket's CORS configuration, from the config file or with `--allow-all` |
| `remove-cors <bucket>` | Remove a bucket's CORS configuration |
| `regions` | List regions where buckets can be created |
| `check` | Check the config file and API token |
| `version` | Display version |

Run `bucket <command> --help` for each command's options. Commands that print data accept `--output json` (`-o json`). `create` and `create-key` also accept `-o env`, which prints the credentials as `AWS_*` environment variable settings.

#### Access keys

`create` issues a key with `readwrite` access to the new bucket only, so the application can't touch any other bucket in the account. Use `--permission read` for a read-only key, `--key-label` to tell several keys for one bucket apart, or `--no-key` to create just the bucket.

Providers show a key's secret only when the key is created. If it is lost, make a new key with `create-key` and revoke the old one with `revoke-key`.

#### Destroying buckets

`destroy` asks you to type `YES` first (skip that with `--no-confirm`). It refuses to destroy a bucket that still holds data unless you pass `--force`, which deletes everything in the bucket. On Backblaze, a bucket whose files have all been deleted can still hold [old versions](#how-it-works-on-backblaze) of them, and needs `--force` too. When the bucket is gone, the access keys that could use only that bucket are revoked.

#### CORS

A web page can only use a bucket directly from the browser, for example to upload files or fetch images with JavaScript, if the bucket's CORS (cross-origin resource sharing) configuration allows requests from that page's site. Buckets start with none.

The quickest setting allows any site to make any request with any headers:
```
bucket create my-uploads --cors-allow-all
bucket set-cors my-uploads --allow-all
```
This also exposes the `ETag` response header, which browser upload libraries need for multipart uploads. CORS doesn't grant access: requests still need a key or a presigned URL. It only decides which sites' pages the browser lets make those requests.

For anything narrower, name a configuration in the config file's `cors:` section, and apply it with `--cors <name>` on `create`, or with `set-cors <bucket> <name>`:

```yaml
cors:
    web-app:
        origins: [https://app.example.com, https://staging.example.com]
        methods: [GET, PUT, HEAD]
        headers: "*"
        max-age: 3600
    public-read:
        origins: "*"
```

An entry is one rule, as above, or a list of rules. Each rule has these keys:

| Key | Required | Description |
|-----|----------|-------------|
| `origins` | Yes | Sites allowed to make requests, such as `https://app.example.com`, or `*` for any. A string or a list |
| `methods` | No | HTTP methods allowed: any of `GET`, `PUT`, `POST`, `DELETE` and `HEAD` (default `GET` and `HEAD`) |
| `headers` | No | Request headers the browser may send, or `*` for any |
| `expose-headers` | No | Response headers the page's JavaScript may read, such as `ETag` |
| `max-age` | No | Seconds the browser may cache the answer to a preflight request |

`set-cors` replaces whatever configuration the bucket had, and `remove-cors` removes it. `info` shows the current rules. Like `destroy`, they refuse buckets not created by `bucket` unless you pass `--all`.

### What counts as created by this tool

`bucket` keeps track of the buckets and keys it created, and by default `list`, `list-keys`, `destroy`, `revoke-key`, `set-cors` and `remove-cors` only deal with those. Pass `--all` to include everything else in the account.

Every key `bucket` issues is named `bucket-cli-<bucket>-<label>`, where the label is `app` unless you choose another with `--key-label`. On Backblaze, `bucket` records that it created a bucket in the bucket's own metadata (its bucket info), as `created-by: bucket-cli`.

Neither Spaces nor R2 has bucket tags (both reject tagging requests as not implemented), so there, to record that it created a bucket, `bucket` also makes a key named `bucket-cli-owner-<bucket>`. It is only a marker: the provider refuses every request made with it, its secret is never kept, and `destroy` removes it along with the bucket. On DigitalOcean it is a Spaces key with no permissions; on Cloudflare it is an API token whose only policy denies access to the bucket. You'll see these keys in the provider's dashboard; leave them alone, or `bucket` will stop recognizing the bucket as its own.

### How it works on DigitalOcean

On DigitalOcean, access keys are managed through the DigitalOcean API with your API token, but buckets can only be created and deleted through the S3 API, which needs a Spaces access key. So, when a command needs the S3 API, `bucket` issues a temporary full-access Spaces key (named `bucket-cli-tmp-<random>`), uses it, and deletes it when the command ends. If a run is killed before it can clean up, the next run deletes any temporary keys more than an hour old.

The API token needs only the `spaces_key` create, read and delete scopes: `bucket` calls no other part of the DigitalOcean API.

Some Spaces behavior that shapes how `bucket` works, measured on a live account:
- Each region's S3 endpoint lists only the buckets in that region, so `list` asks every region, in parallel.
- Creating a Spaces key takes about 5 seconds and deleting one about 2, so the temporary key adds about 7 seconds to every command that touches buckets. New keys work as soon as the API returns them, but `bucket` retries for up to 90 seconds in case they don't.
- A bucket can still show up in `list` for a short time after it has been destroyed.
- Key names are limited to 3-128 characters. The longest name `bucket` can make (a 63-character bucket name with a 32-character label) is 107.

### How it works on Cloudflare

On Cloudflare, an R2 access key is an API token. `bucket` issues a token whose only permissions are to read (and, for a `readwrite` key, write) the objects in one bucket. Its S3 access key is the token's ID, and its secret key is the SHA-256 hash of the token's value, which Cloudflare shows only when the token is created. That is why the API token in the config file needs **Account API Tokens: Edit**: it makes the per-bucket tokens. Keys show up in the dashboard under **Manage Account**, **Account API Tokens**; `list-keys --all` lists every account token, including the one in the config file, which `bucket` reports as a key with access to every bucket.

Buckets, their locations and their CORS rules are handled through the Cloudflare API. For listing and deleting objects, `bucket` turns the API token from the config file into an S3 key in the same way, so, unlike on DigitalOcean, no temporary key is needed.

Some R2 behavior that shapes how `bucket` works, measured on a live account:
- Every bucket in an account has the same S3 endpoint, `https://<account-id>.r2.cloudflarestorage.com`, and applications should use the region `auto`, which is what `bucket` prints. A bucket's region (`enam` and so on) is a location hint, which Cloudflare treats as a preference.
- Bucket names need only be unique within your account, not among all Cloudflare customers.
- A new key takes about 3 seconds to start working; `bucket` waits for that before printing it, so the settings work straight away.
- A new CORS configuration takes a few seconds to apply (Cloudflare says up to 30).
- Buckets in a jurisdiction (such as the EU jurisdiction) aren't supported: `bucket` neither creates nor lists them.
- API token names are limited to 120 characters, which still fits the longest name `bucket` makes.

### How it works on Backblaze

On Backblaze, the application key from the config file does everything, so no temporary key is needed. Creating buckets and managing keys goes through Backblaze's own API, and the rest through its S3 API. The account's master application key can't be used, because the S3 API doesn't accept it.

Backblaze always keeps old versions of files, including deleted ones, and by default keeps (and bills for) them forever. So `create` sets the bucket's lifecycle rule to keep only the last version of each file: once a file is replaced or deleted, the old version is removed after about a day. That also means you have only about a day to recover a file deleted or overwritten by mistake. To keep old versions longer, change the bucket's lifecycle settings in the web console. `info` counts only current files.

A key issued for one bucket can't list the account's buckets. Applications that only use their own bucket don't need to, but one that lists buckets to test its connection will get an "access denied" error. Backblaze could allow it, but the key would then see the names of all your buckets.

Some B2 behavior that shapes how `bucket` works, measured on a live account:
- An account has one region, which `bucket` reads from the S3 address Backblaze gives when it logs in.
- Bucket names must be 6 to 63 characters long, can't start with `b2-`, and are shared by all Backblaze customers.
- New keys work as soon as the API returns them.
- Key names are limited to 100 characters, less than the longest name `bucket` can make (107), so `create` and `create-key` refuse a bucket name and label that are too long together.
- A read-only key that tries to upload may have its connection dropped instead of getting an "access denied" error.

CORS rules set in the Backblaze web console or through its own API aren't visible to the S3 API, so `info` doesn't show them.

## Development

`bucket` is written in Python (3.10 or later) and licensed under AGPL-3.0-only. It follows the conventions of its sibling, [machine](https://github.com/stirlingbridge/machine).

- **CLI framework:** [Click](https://click.palletsprojects.com/) 8.1.7
- **Provider APIs:** requests for the DigitalOcean REST API (Spaces keys), the Cloudflare API (R2 buckets, CORS and API tokens) and the Backblaze B2 API (buckets and application keys), boto3 for the S3 API (buckets and objects)
- **Config:** ruamel.yaml
- **Build tooling:** [uv](https://docs.astral.sh/uv/) for dependency management, hatchling as the build backend, [shiv](https://github.com/linkedin/shiv) for the single-file executable
- **Lint and format:** ruff, with line length 132, maximum complexity 25 and E203 ignored (see `pyproject.toml`)

```
uv sync                     # Install dependencies (creates .venv)
uv run bucket --help        # Run the CLI
uv run pytest tests/        # Run unit tests
make test-e2e               # Run end-to-end tests against a real account (needs E2E_DO_TOKEN, or see tests/E2E.md for the other providers)
./sh/lint.sh [--fix]        # Lint and format check; --fix reformats first
./sh/build-package.sh       # Build build/bucket, a single-file shiv executable
```

`make dev`, `make test`, `make lint` and `make build` are shortcuts for the same commands. End-to-end tests are described in [tests/E2E.md](tests/E2E.md).

### Project structure

```
bucket/              # Main package
  main.py            # Click group entry point; turns provider errors into friendly messages
  config.py          # Config file loading and writing
  provider.py        # Abstract StorageProvider base class and data types
  util.py            # Key naming, credential output, shared helpers
  di.py              # Global CLI options
  providers/         # Provider implementations
    __init__.py      # Provider registry and factory
    digitalocean.py  # DigitalOcean Spaces provider
    cloudflare.py    # Cloudflare R2 provider
    backblaze.py     # Backblaze B2 provider
    s3.py            # S3 bucket operations shared by the providers (CORS, usage, emptying and deleting)
  subcommands/       # One module per Click subcommand
tests/               # pytest; fake_provider.py is an in-memory provider for CLI tests
sh/                  # Shell scripts (build, lint, dev setup)
```

### Conventions

- Status messages go to stderr and results to stdout, so `-o json` output can be piped.
- Each provider records which buckets the tool created, through `mark_owned`, `unmark_owned` and `owned_bucket_names`. A provider that can store metadata on a bucket should use that, as Backblaze does; DigitalOcean and Cloudflare use the marker keys described in [What counts as created by this tool](#what-counts-as-created-by-this-tool).
- A provider whose applications need a different S3 region from the bucket's own region name overrides `signing_region` (Cloudflare returns `auto`). `region_descriptions` gives plain names for cryptic region codes, and `saved_config` returns settings `init` should write, such as Cloudflare's account ID. `validate_key_name` rejects access key names the provider won't accept, before anything is created.
- Providers release anything temporary, such as DigitalOcean's temporary key, in `close()`. The CLI registers it with Click's `call_on_close`, so it runs however the command ends.
- The minimum token scopes (`spaces_key` create, read and delete) follow from the API calls the code makes. The end-to-end tests pass in CI with a token limited to those plus `spaces:read` and `spaces:update`, which aren't used. A token with no scopes beyond the three `spaces_key` ones hasn't been tested.

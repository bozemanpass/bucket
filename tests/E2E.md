# End-to-End Tests

These tests check that `bucket` can create and manage real buckets and access keys on a cloud provider, and that the keys it issues really are limited to their bucket. They are **not** run as part of the normal test suite, because they take a few minutes and use a real account.

```
E2E_DO_TOKEN=dop_v1_... uv run pytest tests/test_e2e.py -v -m e2e
E2E_PROVIDER=cloudflare E2E_CF_TOKEN=cfat_... uv run pytest tests/test_e2e.py -v -m e2e
E2E_PROVIDER=backblaze E2E_B2_KEY_ID=... E2E_B2_KEY=... uv run pytest tests/test_e2e.py -v -m e2e
E2E_PROVIDER=aws E2E_AWS_KEY_ID=... E2E_AWS_KEY=... uv run pytest tests/test_e2e.py -v -m e2e
E2E_PROVIDER=gcp E2E_GCP_CREDENTIALS_FILE=... uv run pytest tests/test_e2e.py -v -m e2e
```

or `make test-e2e`, with the same variables set. One run tests one provider; CI runs one job per provider.

## What they do

The tests create two buckets named `bucket-cli-e2e-<random>` (one with an access key, one without), and then:
- write and read an object with the issued key
- check that the issued key can't reach the other bucket or delete its own
- check that a read-only key can read but not write
- set an allow-all CORS configuration, check that a browser-style preflight request is accepted, and remove it
- revoke a key and destroy both buckets
- on Backblaze, check that a bucket still holding old versions of deleted files is destroyed only with `--force`

At the end they check that no keys were left behind. Cleanup also runs if a test fails part way. Other buckets and keys in the account are only read, never changed.

Spaces is billed as a monthly subscription that starts with the account's first bucket. If the test account has no other buckets, running the tests starts that subscription. R2 and B2 are billed by use, and the tests stay well within their free allowances. S3 and Google Cloud Storage are billed by use too, and a run costs a tiny fraction of a cent.

## Prerequisites (DigitalOcean)

A DigitalOcean account with a payment method, and an API token with Full Access or these custom scopes:

| Scope | Access | Used for |
|---|---|---|
| `spaces_key` | create, read, delete | Issuing, listing and revoking access keys, including the tool's temporary keys and ownership markers |

`bucket` never calls any other part of the DigitalOcean API: buckets and objects are handled over S3, using the Spaces keys it issues. Note that a token that can create Spaces keys can create a full-access one, so it effectively controls all Spaces data in the account. Consider running CI in a DigitalOcean team that holds nothing but the test buckets.

## Prerequisites (Cloudflare)

A Cloudflare account with R2 enabled, and an account API token (made under **Manage Account**, **Account API Tokens**) with these permissions, both at the Account level:

| Permission | Used for |
|---|---|
| Workers R2 Storage: Edit | Creating, listing and deleting buckets, setting CORS, and (as an S3 key) listing and deleting objects |
| Account API Tokens: Edit | Issuing, listing and revoking the per-bucket tokens that serve as access keys, and the ownership markers |

As on DigitalOcean, a token that can create tokens can give itself any access to the account, so consider a Cloudflare account that holds nothing but the test buckets.

## Prerequisites (Backblaze)

A Backblaze account with B2 enabled, and an application key made in the web console with access to **All** buckets and the **Read and Write** type of access. The master application key doesn't work. The key must have these capabilities, which a key made that way does:

| Capabilities | Used for |
|---|---|
| `listKeys`, `writeKeys`, `deleteKeys` | Issuing, listing and revoking access keys |
| `listBuckets`, `readBuckets`, `writeBuckets`, `deleteBuckets` | Creating, listing and deleting buckets, and setting CORS |
| `listFiles`, `readFiles`, `writeFiles`, `deleteFiles` | Listing and deleting objects |

As with the others, a key that can create keys can get any access to the account, so consider a Backblaze account that holds nothing but the test buckets.

## Prerequisites (AWS)

An AWS account, and the access key made by the script that `bucket init --provider aws` prints (see [Quick start on AWS](../README.md#quick-start-on-aws)). That key can't do anything outside S3, but it controls all the S3 data in the account, so consider an AWS account that holds nothing but the test buckets.

## Prerequisites (GCP)

A GCP project linked to a billing account, and the key file made by the script that `bucket init --provider gcp` prints (see [Quick start on GCP](../README.md#quick-start-on-gcp)). The key controls all the storage in the project and can delete its service accounts, so use a project that holds nothing but the test buckets.

## Environment Variables

| Variable | Required | Description |
|---|---|---|
| `E2E_PROVIDER` | No | `digital-ocean` (default), `cloudflare`, `backblaze`, `aws` or `gcp` |
| `E2E_DO_TOKEN` | For DigitalOcean | DigitalOcean API token (`BUCKET_DO_TOKEN` is accepted as a fallback) |
| `E2E_CF_TOKEN` | For Cloudflare | Cloudflare account API token (`BUCKET_CF_TOKEN` is accepted as a fallback) |
| `E2E_B2_KEY_ID` | For Backblaze | The application key's keyID (`BUCKET_B2_KEY_ID` is accepted as a fallback) |
| `E2E_B2_KEY` | For Backblaze | The applicationKey (`BUCKET_B2_KEY` is accepted as a fallback) |
| `E2E_AWS_KEY_ID` | For AWS | The access key ID (`BUCKET_AWS_KEY_ID` is accepted as a fallback) |
| `E2E_AWS_KEY` | For AWS | The secret access key (`BUCKET_AWS_KEY` is accepted as a fallback) |
| `E2E_GCP_CREDENTIALS_FILE` | For GCP | Path of the key file (`BUCKET_GCP_CREDENTIALS_FILE` is accepted as a fallback) |
| `E2E_REGION` | No | Region for the test buckets (default: `nyc3` on DigitalOcean, `enam` on Cloudflare, `us-west-2` on AWS, `us-west1` on GCP, the account's only region on Backblaze) |

In CI, the credentials are the `E2E_DO_TOKEN`, `E2E_CF_TOKEN`, `E2E_B2_KEY_ID`, `E2E_B2_KEY`, `E2E_AWS_KEY_ID`, `E2E_AWS_KEY` and `E2E_GCP_KEY` secrets of the `e2e` environment. `E2E_GCP_KEY` holds the contents of the key file. The `E2E_REGION` variable sets the DigitalOcean job's region and `E2E_CF_REGION` the Cloudflare job's. The tests skip themselves when their credentials aren't set, but a CI job whose secrets are missing fails.

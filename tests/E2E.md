# End-to-End Tests

These tests check that `bucket` can create and manage real buckets and access keys on a cloud provider, and that the keys it issues really are limited to their bucket. They are **not** run as part of the normal test suite, because they take a few minutes and use a real account.

```
E2E_DO_TOKEN=dop_v1_... uv run pytest tests/test_e2e.py -v -m e2e
E2E_PROVIDER=cloudflare E2E_CF_TOKEN=cfat_... uv run pytest tests/test_e2e.py -v -m e2e
```

or `make test-e2e`, with the same variables set. One run tests one provider; CI runs one job per provider.

## What they do

The tests create two buckets named `bucket-cli-e2e-<random>` (one with an access key, one without), and then:
- write and read an object with the issued key
- check that the issued key can't reach the other bucket or delete its own
- check that a read-only key can read but not write
- set an allow-all CORS configuration, check that a browser-style preflight request is accepted, and remove it
- revoke a key and destroy both buckets

At the end they check that no keys were left behind. Cleanup also runs if a test fails part way. Other buckets and keys in the account are only read, never changed.

Spaces is billed as a monthly subscription that starts with the account's first bucket. If the test account has no other buckets, running the tests starts that subscription. R2 is billed by use, and the tests stay well within its free allowance.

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

## Environment Variables

| Variable | Required | Description |
|---|---|---|
| `E2E_PROVIDER` | No | `digital-ocean` (default) or `cloudflare` |
| `E2E_DO_TOKEN` | For DigitalOcean | DigitalOcean API token (`BUCKET_DO_TOKEN` is accepted as a fallback) |
| `E2E_CF_TOKEN` | For Cloudflare | Cloudflare account API token (`BUCKET_CF_TOKEN` is accepted as a fallback) |
| `E2E_REGION` | No | Region for the test buckets (default: `nyc3` on DigitalOcean, `enam` on Cloudflare) |

In CI, the tokens are the `E2E_DO_TOKEN` and `E2E_CF_TOKEN` secrets of the `e2e` environment. The `E2E_REGION` variable sets the DigitalOcean job's region and `E2E_CF_REGION` the Cloudflare job's. A job whose token secret isn't set skips its tests.

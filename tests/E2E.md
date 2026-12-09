# End-to-End Tests

These tests check that `bucket` can create and manage real buckets and access keys on a cloud provider, and that the keys it issues really are limited to their bucket. They are **not** run as part of the normal test suite, because they take a few minutes and use a real account.

```
E2E_DO_TOKEN=dop_v1_... uv run pytest tests/test_e2e.py -v -m e2e
```

or `make test-e2e`, with `E2E_DO_TOKEN` set.

## What they do

The tests create two buckets named `bucket-cli-e2e-<random>` (one with an access key, one without), and then:
- write and read an object with the issued key
- check that the issued key can't reach the other bucket or delete its own
- check that a read-only key can read but not write
- set an allow-all CORS configuration, check that a browser-style preflight request is accepted, and remove it
- revoke a key and destroy both buckets

At the end they check that no keys were left behind. Cleanup also runs if a test fails part way. Other buckets and keys in the account are only read, never changed.

Spaces is billed as a monthly subscription that starts with the account's first bucket. If the test account has no other buckets, running the tests starts that subscription.

## Prerequisites (DigitalOcean)

A DigitalOcean account with a payment method, and an API token with Full Access or these custom scopes:

| Scope | Access | Used for |
|---|---|---|
| `spaces_key` | create, read, delete | Issuing, listing and revoking access keys, including the tool's temporary keys and ownership markers |

`bucket` never calls any other part of the DigitalOcean API: buckets and objects are handled over S3, using the Spaces keys it issues. Note that a token that can create Spaces keys can create a full-access one, so it effectively controls all Spaces data in the account. Consider running CI in a DigitalOcean team that holds nothing but the test buckets.

## Environment Variables

| Variable | Required | Description |
|---|---|---|
| `E2E_DO_TOKEN` | Yes | DigitalOcean API token (`BUCKET_DO_TOKEN` is accepted as a fallback) |
| `E2E_REGION` | No | Region for the test buckets (default: `nyc3`) |

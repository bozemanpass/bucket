"""End-to-end tests that create real buckets and access keys on a cloud provider.

These tests need a real cloud account and are NOT run as part of the normal test
suite. They must be invoked explicitly:

    uv run pytest tests/test_e2e.py -v -m e2e

Environment variables:
    E2E_PROVIDER    - digital-ocean (the default) or cloudflare
    E2E_DO_TOKEN    - DigitalOcean API token (BUCKET_DO_TOKEN is also accepted)
    E2E_CF_TOKEN    - Cloudflare account API token (BUCKET_CF_TOKEN is also accepted)
    E2E_REGION      - Region for the test buckets (default: nyc3 on DigitalOcean, enam on Cloudflare)

The tests create two buckets named bucket-cli-e2e-<random>, check that the keys
`bucket` issues work and are limited to their bucket, and destroy everything they
made. Other buckets and keys in the account are only read, never changed.
See tests/E2E.md.
"""

import json
import os
import subprocess
import time
import uuid

import pytest

from bucket.constants import OWNER_KEY_NAME_PREFIX

# Per provider: the config key for the token, the variables it may come from, and the default region.
PROVIDERS = {
    "digital-ocean": ("access-token", ("E2E_DO_TOKEN", "BUCKET_DO_TOKEN"), "nyc3"),
    "cloudflare": ("api-token", ("E2E_CF_TOKEN", "BUCKET_CF_TOKEN"), "enam"),
}
# `or` rather than get() defaults: a workflow input left blank arrives as "".
E2E_PROVIDER = os.environ.get("E2E_PROVIDER") or "digital-ocean"
TOKEN_KEY, TOKEN_VARS, DEFAULT_REGION = PROVIDERS[E2E_PROVIDER]
TOKEN_VAR = next((v for v in TOKEN_VARS if os.environ.get(v)), None)
E2E_REGION = os.environ.get("E2E_REGION") or DEFAULT_REGION
PROVIDER_CONFIG = {TOKEN_KEY: os.environ.get(TOKEN_VAR or "", ""), "region": E2E_REGION}

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.skipif(not TOKEN_VAR, reason=f"{TOKEN_VARS[0]} is not set"),
]


def run_bucket(*args, config_file):
    """Run the bucket CLI as a subprocess with the given arguments."""
    cmd = ["uv", "run", "bucket", "--config-file", str(config_file), *args]
    return subprocess.run(cmd, capture_output=True, text=True, timeout=600)


def run_ok(*args, config_file):
    result = run_bucket(*args, config_file=config_file)
    assert result.returncode == 0, f"bucket {' '.join(args)} failed:\nstdout: {result.stdout}\nstderr: {result.stderr}"
    return result


def s3_client(creds):
    import boto3
    from botocore.config import Config

    return boto3.client(
        "s3",
        endpoint_url=creds["endpoint"],
        region_name=creds["region"],
        aws_access_key_id=creds["access_key"],
        aws_secret_access_key=creds["secret_key"],
        config=Config(request_checksum_calculation="when_required", response_checksum_validation="when_required"),
    )


def error_code(fn):
    """Call fn and return the S3 error code it fails with, or None if it succeeds."""
    from botocore.exceptions import ClientError

    try:
        fn()
    except ClientError as e:
        return e.response["Error"]["Code"]
    return None


def is_test_key(key, names):
    """Keys for the test buckets: issued for them, or marking them as created by the tool."""
    return any(b in names.values() for b in key.buckets()) or key.name in {OWNER_KEY_NAME_PREFIX + n for n in names.values()}


def account_keys():
    """Every key in the account, read directly so temporary keys are included."""
    from bucket.providers import create_provider

    return create_provider(E2E_PROVIDER, PROVIDER_CONFIG).list_keys()


def signing_region():
    from bucket.providers import create_provider

    return create_provider(E2E_PROVIDER, PROVIDER_CONFIG).signing_region(E2E_REGION)


@pytest.fixture(scope="module")
def config_file(tmp_path_factory):
    path = tmp_path_factory.mktemp("e2e") / "config.yml"
    # The token is referenced, not written into the file.
    path.write_text(f"{E2E_PROVIDER}:\n    {TOKEN_KEY}: ${{{TOKEN_VAR}}}\n    region: {E2E_REGION}\n")
    return path


@pytest.fixture(scope="module")
def names():
    suffix = uuid.uuid4().hex[:8]
    return {"main": f"bucket-cli-e2e-{suffix}", "other": f"bucket-cli-e2e-{suffix}-other"}


@pytest.fixture(scope="module", autouse=True)
def cleanup(config_file, names):
    """Destroy whatever the tests made, even if they fail part way."""
    yield
    for name in names.values():
        run_bucket("destroy", "--no-confirm", "--force", "--all", name, config_file=config_file)
    # Revoke keys left for the test buckets if destroy didn't get to them.
    for key in account_keys():
        if is_test_key(key, names):
            run_bucket("revoke-key", "--no-confirm", "--all", key.access_key, config_file=config_file)


@pytest.mark.e2e
class TestBucketLifecycle:
    """Ordered: each test builds on the state left by the ones before it."""

    creds = {}

    def test_check(self, config_file):
        result = run_ok("check", config_file=config_file)
        assert "All checks passed" in result.stdout

    def test_create(self, config_file, names):
        result = run_ok("create", names["main"], "-o", "json", config_file=config_file)
        creds = json.loads(result.stdout)
        assert creds["bucket"] == names["main"]
        assert creds["region"] == signing_region()
        assert creds["permission"] == "readwrite"
        assert creds["access_key"] and creds["secret_key"]
        TestBucketLifecycle.creds["readwrite"] = creds

    def test_create_second_bucket_without_key(self, config_file, names):
        run_ok("create", names["other"], "--no-key", config_file=config_file)

    def test_list_shows_created_buckets(self, config_file, names):
        listed = json.loads(run_ok("list", "-o", "json", config_file=config_file).stdout)
        for name in names.values():
            mine = [b for b in listed if b["name"] == name]
            assert len(mine) == 1
            assert mine[0]["region"] == E2E_REGION
            assert mine[0]["managed"] is True

    def test_create_existing_bucket_fails(self, config_file, names):
        result = run_bucket("create", names["main"], config_file=config_file)
        assert result.returncode == 1
        assert "already have a bucket" in result.stderr

    def test_readwrite_key_works_on_its_bucket(self, names):
        s3 = s3_client(self.creds["readwrite"])
        bucket = names["main"]
        s3.put_object(Bucket=bucket, Key="hello.txt", Body=b"hello")
        assert s3.get_object(Bucket=bucket, Key="hello.txt")["Body"].read() == b"hello"
        assert [o["Key"] for o in s3.list_objects_v2(Bucket=bucket)["Contents"]] == ["hello.txt"]

    def test_readwrite_key_is_limited_to_its_bucket(self, names):
        s3 = s3_client(self.creds["readwrite"])
        assert error_code(lambda: s3.list_objects_v2(Bucket=names["other"])) == "AccessDenied"
        assert error_code(lambda: s3.put_object(Bucket=names["other"], Key="x", Body=b"x")) == "AccessDenied"
        assert error_code(lambda: s3.delete_bucket(Bucket=names["main"])) == "AccessDenied"

    def test_create_read_key(self, config_file, names):
        result = run_ok(
            "create-key", names["main"], "--permission", "read", "--key-label", "reader", "-o", "json", config_file=config_file
        )
        creds = json.loads(result.stdout)
        assert creds["permission"] == "read"
        TestBucketLifecycle.creds["read"] = creds

    def test_read_key_can_read_but_not_write(self, names):
        s3 = s3_client(self.creds["read"])
        assert s3.get_object(Bucket=names["main"], Key="hello.txt")["Body"].read() == b"hello"
        assert error_code(lambda: s3.put_object(Bucket=names["main"], Key="nope.txt", Body=b"x")) == "AccessDenied"

    def test_info(self, config_file, names):
        info = json.loads(run_ok("info", names["main"], "-o", "json", config_file=config_file).stdout)
        assert info["objects"] == 1
        assert info["size_bytes"] == len(b"hello")
        assert sorted(k["access_key"] for k in info["keys"]) == sorted(c["access_key"] for c in self.creds.values())

    def test_cors(self, config_file, names):
        run_ok("set-cors", names["main"], "--allow-all", config_file=config_file)
        (rule,) = json.loads(run_ok("info", names["main"], "-o", "json", config_file=config_file).stdout)["cors"]
        assert rule["origins"] == ["*"] and rule["headers"] == ["*"]
        assert sorted(rule["methods"]) == ["DELETE", "GET", "HEAD", "POST", "PUT"]
        # A browser sends a preflight request before a cross-origin PUT; the bucket must allow it.
        import requests

        url = f"{self.creds['readwrite']['endpoint']}/{names['main']}/hello.txt"
        headers = {"Origin": "https://example.com", "Access-Control-Request-Method": "PUT"}
        # R2 takes a few seconds to apply a new CORS configuration (Cloudflare says up to 30).
        deadline = time.monotonic() + 60
        while True:
            response = requests.options(url, headers=headers, timeout=30)
            if response.ok or time.monotonic() > deadline:
                break
            time.sleep(3)
        assert response.ok and response.headers.get("Access-Control-Allow-Origin") in ("*", "https://example.com")
        run_ok("remove-cors", names["main"], config_file=config_file)
        assert json.loads(run_ok("info", names["main"], "-o", "json", config_file=config_file).stdout)["cors"] == []

    def test_revoke_key(self, config_file, names):
        access_key = self.creds["read"]["access_key"]
        run_ok("revoke-key", "--no-confirm", access_key, config_file=config_file)
        listed = run_ok("list-keys", names["main"], "-q", config_file=config_file).stdout.split()
        assert access_key not in listed
        assert self.creds["readwrite"]["access_key"] in listed

    def test_destroy_non_empty_bucket_refused(self, config_file, names):
        result = run_bucket("destroy", "--no-confirm", names["main"], config_file=config_file)
        assert result.returncode == 1
        assert "not empty" in result.stderr

    def test_destroy(self, config_file, names):
        run_ok("destroy", "--no-confirm", "--force", names["main"], config_file=config_file)
        run_ok("destroy", "--no-confirm", names["other"], config_file=config_file)
        listed = run_ok("list", "-q", "--all", config_file=config_file).stdout.split()
        assert names["main"] not in listed and names["other"] not in listed

    def test_nothing_left_behind(self, names):
        leftovers = [k.name for k in account_keys() if k.is_temporary() or is_test_key(k, names)]
        assert leftovers == []

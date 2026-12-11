"""End-to-end tests that create real buckets and access keys on a cloud provider.

These tests need a real cloud account and are NOT run as part of the normal test
suite. They must be invoked explicitly:

    uv run pytest tests/test_e2e.py -v -m e2e

Environment variables:
    E2E_PROVIDER    - digital-ocean (the default), cloudflare, backblaze, aws or gcp
    E2E_DO_TOKEN    - DigitalOcean API token (BUCKET_DO_TOKEN is also accepted)
    E2E_CF_TOKEN    - Cloudflare account API token (BUCKET_CF_TOKEN is also accepted)
    E2E_B2_KEY_ID   - Backblaze application key's keyID (BUCKET_B2_KEY_ID is also accepted)
    E2E_B2_KEY      - Backblaze applicationKey (BUCKET_B2_KEY is also accepted)
    E2E_AWS_KEY_ID  - AWS access key ID (BUCKET_AWS_KEY_ID is also accepted)
    E2E_AWS_KEY     - AWS secret access key (BUCKET_AWS_KEY is also accepted)
    E2E_GCP_CREDENTIALS_FILE - path of a GCP key file (BUCKET_GCP_CREDENTIALS_FILE is also accepted)
    E2E_REGION      - Region for the test buckets (default: nyc3 on DigitalOcean, enam on Cloudflare,
                      us-west-2 on AWS, us-west1 on GCP; on Backblaze, the account's only region)

The tests create two buckets named bucket-cli-e2e-<random>, check that the keys
`bucket` issues work and are limited to their bucket, and destroy everything they
made. Other buckets and keys in the account are only read, never changed.
See tests/E2E.md.
"""

import functools
import json
import os
import subprocess
import time
import uuid

import pytest

from bucket.constants import OWNER_KEY_NAME_PREFIX

# Per provider: the config keys for its credentials with the variables each may come from, and the
# default region (None to ask the provider).
PROVIDERS = {
    "digital-ocean": ({"access-token": ("E2E_DO_TOKEN", "BUCKET_DO_TOKEN")}, "nyc3"),
    "cloudflare": ({"api-token": ("E2E_CF_TOKEN", "BUCKET_CF_TOKEN")}, "enam"),
    "backblaze": ({"key-id": ("E2E_B2_KEY_ID", "BUCKET_B2_KEY_ID"), "application-key": ("E2E_B2_KEY", "BUCKET_B2_KEY")}, None),
    "aws": (
        {"access-key-id": ("E2E_AWS_KEY_ID", "BUCKET_AWS_KEY_ID"), "secret-access-key": ("E2E_AWS_KEY", "BUCKET_AWS_KEY")},
        "us-west-2",
    ),
    "gcp": ({"credentials-file": ("E2E_GCP_CREDENTIALS_FILE", "BUCKET_GCP_CREDENTIALS_FILE")}, "us-west1"),
}
# `or` rather than get() defaults: a workflow input left blank arrives as "".
E2E_PROVIDER = os.environ.get("E2E_PROVIDER") or "digital-ocean"
CREDENTIALS, DEFAULT_REGION = PROVIDERS[E2E_PROVIDER]
# The variable each credential comes from, or None if it isn't set.
CREDENTIAL_VARS = {key: next((v for v in names if os.environ.get(v)), None) for key, names in CREDENTIALS.items()}
# The S3 error codes that mean a key isn't allowed to do something. R2 answers with either one, and not
# always the same one for the same request.
REFUSED_CODES = {"AccessDenied", "Unauthorized"} if E2E_PROVIDER == "cloudflare" else {"AccessDenied"}
MISSING = [CREDENTIALS[key][0] for key, var in CREDENTIAL_VARS.items() if not var]

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.skipif(bool(MISSING), reason=f"{', '.join(MISSING)} not set"),
]


def make_provider():
    from bucket.providers import create_provider

    return create_provider(E2E_PROVIDER, {key: os.environ[var] for key, var in CREDENTIAL_VARS.items()})


@functools.lru_cache
def e2e_region():
    return os.environ.get("E2E_REGION") or DEFAULT_REGION or make_provider().list_regions()[0]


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


def assert_write_refused(creds, bucket):
    """Check that a key can't write to a bucket. Backblaze can drop the connection rather than answer
    with an error when it refuses an upload, so a dropped connection counts there too."""
    from botocore.exceptions import ClientError, ConnectionClosedError

    try:
        s3_client(creds).put_object(Bucket=bucket, Key="refused.txt", Body=b"x")
    except ClientError as e:
        assert e.response["Error"]["Code"] in REFUSED_CODES
    except ConnectionClosedError:
        assert E2E_PROVIDER == "backblaze"
    else:
        pytest.fail(f"the key could write to {bucket}")


def is_test_key(key, names):
    """Keys for the test buckets: issued for them, or marking them as created by the tool."""
    return any(b in names.values() for b in key.buckets()) or key.name in {OWNER_KEY_NAME_PREFIX + n for n in names.values()}


def account_keys():
    """Every key in the account, read directly so temporary keys are included."""
    return make_provider().list_keys()


def signing_region():
    return make_provider().signing_region(e2e_region())


@pytest.fixture(scope="module")
def config_file(tmp_path_factory):
    path = tmp_path_factory.mktemp("e2e") / "config.yml"
    # The credentials are referenced, not written into the file.
    lines = [f"{E2E_PROVIDER}:", *(f"    {key}: ${{{var}}}" for key, var in CREDENTIAL_VARS.items()), f"    region: {e2e_region()}"]
    path.write_text("\n".join(lines) + "\n")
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
            assert mine[0]["region"] == e2e_region()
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
        assert error_code(lambda: s3.list_objects_v2(Bucket=names["other"])) in REFUSED_CODES
        assert_write_refused(self.creds["readwrite"], names["other"])
        assert error_code(lambda: s3.delete_bucket(Bucket=names["main"])) in REFUSED_CODES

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
        assert error_code(lambda: s3.delete_object(Bucket=names["main"], Key="hello.txt")) in REFUSED_CODES
        assert_write_refused(self.creds["read"], names["main"])
        # The upload really was refused, however the provider said so.
        listed = s3.list_objects_v2(Bucket=names["main"])["Contents"]
        assert [o["Key"] for o in listed] == ["hello.txt"]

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
        # Google can go on listing a revoked key for a few seconds.
        deadline = time.monotonic() + 60
        while True:
            listed = run_ok("list-keys", names["main"], "-q", config_file=config_file).stdout.split()
            if access_key not in listed or time.monotonic() > deadline:
                break
            time.sleep(3)
        assert access_key not in listed
        assert self.creds["readwrite"]["access_key"] in listed

    def test_destroy_non_empty_bucket_refused(self, config_file, names):
        result = run_bucket("destroy", "--no-confirm", names["main"], config_file=config_file)
        assert result.returncode == 1
        assert "not empty" in result.stderr

    @pytest.mark.skipif(E2E_PROVIDER != "backblaze", reason="only Backblaze buckets keep old versions")
    def test_destroy_refused_while_old_versions_remain(self, config_file, names):
        s3_client(self.creds["readwrite"]).delete_object(Bucket=names["main"], Key="hello.txt")
        assert json.loads(run_ok("info", names["main"], "-o", "json", config_file=config_file).stdout)["objects"] == 0
        result = run_bucket("destroy", "--no-confirm", names["main"], config_file=config_file)
        assert result.returncode == 1
        assert "old versions" in result.stderr and "--force" in result.stderr

    def test_destroy(self, config_file, names):
        run_ok("destroy", "--no-confirm", "--force", names["main"], config_file=config_file)
        run_ok("destroy", "--no-confirm", names["other"], config_file=config_file)
        # Spaces can go on listing a deleted bucket for a while, so allow it time to disappear.
        deadline = time.monotonic() + 120
        while True:
            listed = run_ok("list", "-q", "--all", config_file=config_file).stdout.split()
            remaining = [n for n in names.values() if n in listed]
            if not remaining or time.monotonic() > deadline:
                break
            time.sleep(5)
        assert remaining == []

    def test_nothing_left_behind(self, names):
        leftovers = [k.name for k in account_keys() if k.is_temporary() or is_test_key(k, names)]
        assert leftovers == []

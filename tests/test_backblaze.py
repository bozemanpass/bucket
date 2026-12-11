from types import SimpleNamespace

import pytest
from botocore.exceptions import ClientError

from bucket.provider import Bucket, BucketExistsError, BucketNotEmptyError, ProviderError
from bucket.providers import backblaze
from bucket.providers.backblaze import (
    AUTHORIZE_URL,
    KEEP_LAST_VERSION_RULE,
    OWNER_INFO,
    READ_CAPABILITIES,
    REQUIRED_CAPABILITIES,
    BackblazeError,
    BackblazeProvider,
)

API = "https://api004.example.test"
REGION = "us-west-004"


def _authorization(**allowed):
    return {
        "accountId": "acct1",
        "authorizationToken": "session",
        "apiInfo": {
            "storageApi": {
                "apiUrl": API,
                "s3ApiUrl": f"https://s3.{REGION}.backblazeb2.com",
                "allowed": {"buckets": None, "capabilities": list(REQUIRED_CAPABILITIES), "namePrefix": None, **allowed},
            }
        },
    }


def _provider(routes=None, authorization=None, key_id="key1"):
    """A provider whose API calls are answered by routes: {operation: body or exception or callable}."""
    provider = BackblazeProvider({"key-id": key_id, "application-key": "secret", "region": REGION})
    calls = []

    def fake_request(method, url, **kwargs):
        if url == AUTHORIZE_URL:
            return authorization or _authorization()
        operation = url.removeprefix(f"{API}/b2api/v4/")
        calls.append((operation, kwargs["json"]))
        answer = routes[operation]
        if callable(answer):
            answer = answer(kwargs["json"])
        if isinstance(answer, Exception):
            raise answer
        return answer

    provider._request = fake_request
    return provider, calls


def _bucket(name, info=None):
    return {"bucketId": f"id-{name}", "bucketName": name, "bucketInfo": info or {}}


def _client_error(code, operation):
    return ClientError({"Error": {"Code": code, "Message": ""}}, operation)


def test_region_comes_from_the_account():
    provider, _ = _provider()
    assert provider.list_regions() == [REGION]
    assert provider.validate_region(REGION) and not provider.validate_region("us-east-005")
    assert provider.endpoint_url(REGION) == "https://s3.us-west-004.backblazeb2.com"
    assert provider.signing_region(REGION) == REGION


def test_check_auth_accepts_console_read_write_key():
    _provider()[0].check_auth()


def test_check_auth_reports_missing_capabilities():
    provider, _ = _provider(authorization=_authorization(capabilities=READ_CAPABILITIES))
    with pytest.raises(ProviderError, match="writeKeys"):
        provider.check_auth()


@pytest.mark.parametrize("limit", [{"buckets": [{"id": "1", "name": "b"}]}, {"namePrefix": "logs/"}])
def test_check_auth_rejects_limited_key(limit):
    provider, _ = _provider(authorization=_authorization(**limit))
    with pytest.raises(ProviderError, match="all buckets"):
        provider.check_auth()


def test_master_key_is_explained():
    provider, _ = _provider(key_id="acct1")
    with pytest.raises(ProviderError, match="master application key"):
        provider.list_regions()


def test_create_bucket_is_private_marked_and_keeps_only_last_versions():
    provider, calls = _provider({"b2_create_bucket": _bucket("my-backups", OWNER_INFO)})
    bucket = provider.create_bucket("my-backups", REGION)
    assert (bucket.name, bucket.region) == ("my-backups", REGION)
    assert calls == [
        (
            "b2_create_bucket",
            {
                "accountId": "acct1",
                "bucketName": "my-backups",
                "bucketType": "allPrivate",
                "bucketInfo": OWNER_INFO,
                "lifecycleRules": [KEEP_LAST_VERSION_RULE],
            },
        )
    ]


def test_create_bucket_maps_taken_name():
    provider, _ = _provider({"b2_create_bucket": BackblazeError("taken", 400, "duplicate_bucket_name")})
    with pytest.raises(BucketExistsError, match="already taken"):
        provider.create_bucket("backups", REGION)


def test_owned_bucket_names_from_metadata():
    buckets = [_bucket("mine", {**OWNER_INFO, "other": "x"}), _bucket("theirs"), _bucket("else", {"created-by": "someone"})]
    provider, _ = _provider({"b2_list_buckets": {"buckets": buckets}})
    assert provider.owned_bucket_names() == {"mine"}


@pytest.mark.parametrize("permission, extra", [("read", []), ("readwrite", ["writeFiles", "deleteFiles"])])
def test_create_key_is_limited_to_bucket(permission, extra):
    def create(params):
        return {**params, "applicationKeyId": "k1", "applicationKey": "s1"}

    provider, calls = _provider({"b2_list_buckets": {"buckets": [_bucket("mine")]}, "b2_create_key": create})
    key = provider.create_key("bucket-cli-mine-app", Bucket("mine", REGION), permission)
    assert (key.access_key, key.secret_key) == ("k1", "s1")
    assert [(g.bucket, g.permission) for g in key.grants] == [("mine", permission)]
    assert calls[-1][1] == {
        "accountId": "acct1",
        "keyName": "bucket-cli-mine-app",
        "capabilities": READ_CAPABILITIES + extra,
        "bucketIds": ["id-mine"],
    }


def test_list_keys_follows_pages_and_names_buckets():
    pages = {
        None: {
            "keys": [{"applicationKeyId": "1", "keyName": "a", "capabilities": ["readFiles"], "bucketIds": ["id-mine"]}],
            "nextApplicationKeyId": "2",
        },
        "2": {
            "keys": [
                {"applicationKeyId": "2", "keyName": "b", "capabilities": list(REQUIRED_CAPABILITIES), "bucketIds": None},
                {"applicationKeyId": "3", "keyName": "c", "capabilities": ["writeFiles"], "bucketIds": ["id-mine", "id-gone"]},
            ],
            "nextApplicationKeyId": None,
        },
    }
    provider, _ = _provider(
        {"b2_list_buckets": {"buckets": [_bucket("mine")]}, "b2_list_keys": lambda p: pages[p.get("startApplicationKeyId")]}
    )
    assert [[(g.bucket, g.permission) for g in k.grants] for k in provider.list_keys()] == [
        [("mine", "read")],
        [("", "readwrite")],
        [("mine", "write"), ("id-gone", "write")],
    ]
    assert [k.access_key for k in provider.list_keys("mine")] == ["1", "3"]


@pytest.mark.parametrize("name, valid", [("abcdef", True), ("abcde", False), ("b2-backups", False), ("My_Bucket", False)])
def test_bucket_name_rules(name, valid):
    assert (_provider()[0].validate_bucket_name(name) is None) is valid


def test_key_name_length_limit():
    provider, _ = _provider()
    assert provider.validate_key_name("x" * 100) is None
    assert "100" in provider.validate_key_name("x" * 101)


class FakeS3:
    def list_objects_v2(self, **kwargs):
        return {}

    def delete_bucket(self, Bucket):
        raise _client_error("BucketNotEmpty", "DeleteBucket")

    def get_bucket_cors(self, Bucket):
        raise _client_error("NoSuchCorsConfiguration", "GetBucketCors")


def test_bucket_holding_only_old_versions_is_reported_as_not_empty():
    provider, _ = _provider()
    provider._s3 = lambda region: FakeS3()
    with pytest.raises(BucketNotEmptyError, match="old versions"):
        provider.delete_bucket(Bucket("mine", REGION))


def test_bucket_without_cors_rules():
    provider, _ = _provider()
    provider._s3 = lambda region: FakeS3()
    assert provider.get_cors(Bucket("mine", REGION)) == []


def _provider_answering(monkeypatch, statuses):
    """A provider whose HTTP requests get these statuses in turn, and a list of the waits between them."""
    provider = BackblazeProvider({"key-id": "key1", "application-key": "secret", "region": REGION})
    waits = []
    monkeypatch.setattr(backblaze.time, "sleep", waits.append)

    def request(method, url, **kwargs):
        status = statuses.pop(0)
        body = {"ok": True} if status == 200 else {"code": "service_unavailable", "message": "Too busy"}
        return SimpleNamespace(status_code=status, ok=status == 200, json=lambda: body)

    provider._session = SimpleNamespace(request=request)
    return provider, waits


def test_tries_again_while_backblaze_is_busy(monkeypatch):
    provider, waits = _provider_answering(monkeypatch, [503, 429, 200])
    assert provider._request("POST", f"{API}/b2api/v4/b2_create_bucket") == {"ok": True}
    assert waits == [1, 2]


@pytest.mark.parametrize("status, attempts", [(503, 6), (400, 1)])
def test_reports_errors_that_last_or_are_not_worth_retrying(monkeypatch, status, attempts):
    statuses = [status] * 10
    provider, _ = _provider_answering(monkeypatch, statuses)
    with pytest.raises(BackblazeError, match="Too busy"):
        provider._request("POST", f"{API}/b2api/v4/b2_create_bucket")
    assert len(statuses) == 10 - attempts

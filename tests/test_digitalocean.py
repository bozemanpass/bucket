import pytest

from bucket.providers import digitalocean
from bucket.providers.digitalocean import DigitalOceanProvider


def _provider(responses):
    provider = DigitalOceanProvider({"access-token": "t", "region": "nyc3"})
    calls = []

    def fake_api(method, path_or_url, **kwargs):
        calls.append((method, path_or_url, kwargs))
        return responses.pop(0)

    provider._api = fake_api
    return provider, calls


def test_list_keys_follows_pagination_and_filters_by_bucket():
    page1 = {
        "keys": [{"access_key": "A", "name": "bucket-cli-b-app", "grants": [{"bucket": "b", "permission": "readwrite"}]}],
        "links": {"pages": {"next": "https://api.digitalocean.com/v2/spaces/keys?page=2&per_page=200&bucket=b"}},
    }
    page2 = {
        "keys": [{"access_key": "B", "name": "other", "grants": [{"bucket": "c", "permission": "read"}]}],
        "links": {"pages": {}},
    }
    provider, calls = _provider([page1, page2])
    keys = provider.list_keys("b")
    assert [k.access_key for k in keys] == ["A"]
    assert calls[0][2]["params"]["bucket"] == "b"
    assert calls[1][1].startswith("https://") and calls[1][2]["params"] is None


def test_create_key_sends_bucket_grant_and_returns_secret():
    created = {"key": {"access_key": "A", "secret_key": "S", "name": "n", "grants": [{"bucket": "b", "permission": "read"}]}}
    provider, calls = _provider([created])
    from bucket.provider import Bucket

    key = provider.create_key("n", Bucket("b", "nyc3"), "read")
    assert key.secret_key == "S"
    assert calls[0][2]["json"] == {"name": "n", "grants": [{"bucket": "b", "permission": "read"}]}


def test_mark_owned_creates_key_without_grants():
    provider, calls = _provider([{"key": {"access_key": "M", "secret_key": "S", "name": "bucket-cli-owner-b", "grants": []}}])
    from bucket.provider import Bucket

    provider.mark_owned(Bucket("b", "nyc3"))
    assert calls[0][2]["json"] == {"name": "bucket-cli-owner-b", "grants": []}


def test_owned_bucket_names_from_marker_keys():
    listing = {
        "keys": [
            {"access_key": "M", "name": "bucket-cli-owner-b", "grants": []},
            {"access_key": "A", "name": "bucket-cli-owner-x-app", "grants": [{"bucket": "owner-x", "permission": "read"}]},
            {"access_key": "C", "name": "unrelated", "grants": []},
        ],
        "links": {},
    }
    provider, _ = _provider([listing])
    assert provider.owned_bucket_names() == {"b"}


def test_close_deletes_temporary_key():
    provider, calls = _provider([{}])
    from bucket.provider import AccessKey

    provider._temp_key = AccessKey("TMP", "bucket-cli-tmp-1234")
    provider.close()
    assert calls == [("DELETE", "/v2/spaces/keys/TMP", {})]
    assert provider._temp_key is None


class _FakeS3:
    def __init__(self):
        self.calls = []

    def put_bucket_cors(self, **kwargs):
        self.calls.append(kwargs)


def test_set_cors_sends_only_given_fields():
    from bucket.provider import Bucket, CorsRule

    provider, _ = _provider([])
    s3 = _FakeS3()
    provider._s3 = lambda region: s3
    provider.set_cors(
        Bucket("b", "nyc3"),
        [CorsRule(origins=["*"], methods=["GET"]), CorsRule(origins=["https://x"], methods=["PUT"], headers=["*"], max_age=0)],
    )
    assert s3.calls == [
        {
            "Bucket": "b",
            "CORSConfiguration": {
                "CORSRules": [
                    {"AllowedOrigins": ["*"], "AllowedMethods": ["GET"]},
                    {"AllowedOrigins": ["https://x"], "AllowedMethods": ["PUT"], "AllowedHeaders": ["*"], "MaxAgeSeconds": 0},
                ]
            },
        }
    ]


def test_get_cors_without_configuration_is_empty():
    from botocore.exceptions import ClientError

    from bucket.provider import Bucket

    class S3:
        def get_bucket_cors(self, **kwargs):
            raise ClientError({"Error": {"Code": "NoSuchCORSConfiguration"}}, "GetBucketCors")

    provider, _ = _provider([])
    provider._s3 = lambda region: S3()
    assert provider.get_cors(Bucket("b", "nyc3")) == []


class FakeKeyApi:
    """Lists and deletes keys. The first deletions answer "not found", and either work or not all the same."""

    def __init__(self, not_found=0, deletes_anyway=False, error_status=404):
        self.keys, self.not_found, self.deletes_anyway, self.error_status = {"AK1", "AK2"}, not_found, deletes_anyway, error_status

    def __call__(self, method, path_or_url, **kwargs):
        if method == "GET":
            return {"keys": [{"access_key": k} for k in sorted(self.keys)]}
        access_key = path_or_url.rsplit("/", 1)[1]
        failing = self.not_found > 0
        self.not_found -= 1
        if not failing or self.deletes_anyway:
            self.keys.discard(access_key)
        if failing:
            raise digitalocean.DigitalOceanError("failed", status=self.error_status)
        return {}


@pytest.fixture
def fake_clock(monkeypatch):
    clock = [0.0]
    monkeypatch.setattr(digitalocean.time, "sleep", lambda seconds: clock.__setitem__(0, clock[0] + seconds))
    monkeypatch.setattr(digitalocean.time, "monotonic", lambda: clock[0])


@pytest.mark.parametrize("not_found, deletes_anyway", [(0, False), (1, True), (2, False)])
def test_delete_key_checks_a_not_found_answer(fake_clock, not_found, deletes_anyway):
    provider = DigitalOceanProvider({"access-token": "t"})
    provider._api = api = FakeKeyApi(not_found, deletes_anyway)
    provider.delete_key("AK1")
    assert api.keys == {"AK2"}


@pytest.mark.parametrize("status", [404, 403])
def test_delete_key_reports_failure_while_the_key_remains(fake_clock, status):
    provider = DigitalOceanProvider({"access-token": "t"})
    provider._api = api = FakeKeyApi(not_found=1000, error_status=status)
    with pytest.raises(digitalocean.DigitalOceanError):
        provider.delete_key("AK1")
    assert api.keys == {"AK1", "AK2"}

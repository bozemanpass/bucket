import hashlib

import pytest

from bucket.provider import Bucket, BucketExistsError, ProviderError
from bucket.providers.cloudflare import (
    API_BASE,
    PERM_ITEM_READ,
    PERM_ITEM_WRITE,
    CloudflareError,
    CloudflareProvider,
    _grants_from_policies,
)

ACCT = "acct1"
BASE = f"{API_BASE}/accounts/{ACCT}"


def _provider(routes, account_id=ACCT):
    """A provider whose API calls are answered by routes: {(method, url): body or exception or callable}."""
    config = {"api-token": "secret-token", "region": "enam"}
    if account_id:
        config["account-id"] = account_id
    provider = CloudflareProvider(config)
    calls = []

    def fake_request(method, url, **kwargs):
        calls.append((method, url, kwargs))
        answer = routes[(method, url)]
        if callable(answer):
            answer = answer(**kwargs)
        if isinstance(answer, Exception):
            raise answer
        return answer

    provider._request = fake_request
    return provider, calls


def _bucket_policy(bucket, groups, effect="allow"):
    return {
        "effect": effect,
        "resources": {f"com.cloudflare.edge.r2.bucket.{ACCT}_default_{bucket}": "*"},
        "permission_groups": [{"id": g} for g in groups],
    }


def test_grants_from_policies():
    policies = [
        _bucket_policy("rw", [PERM_ITEM_READ, PERM_ITEM_WRITE]),
        _bucket_policy("ro", [PERM_ITEM_READ]),
        _bucket_policy("denied", [PERM_ITEM_READ, PERM_ITEM_WRITE], effect="deny"),
        {
            "effect": "allow",
            "resources": {f"com.cloudflare.api.account.{ACCT}": "*"},
            "permission_groups": [{"id": "x", "name": "Workers R2 Storage Write"}, {"id": "y", "name": "Account API Tokens Write"}],
        },
    ]
    grants = [(g.bucket, g.permission) for g in _grants_from_policies(policies)]
    assert grants == [("rw", "readwrite"), ("ro", "read"), ("", "readwrite")]


def test_create_key_scopes_token_to_bucket_and_derives_s3_secret():
    created = {"id": "tok1", "name": "bucket-cli-b-app", "value": "tokenvalue", "issued_on": "2026-12-08T00:00:00Z"}
    provider, calls = _provider({("POST", f"{BASE}/tokens"): {"result": created}})
    provider._wait_until_usable = lambda key, bucket: None
    key = provider.create_key("bucket-cli-b-app", Bucket("b", "enam"), "read")
    assert key.access_key == "tok1"
    assert key.secret_key == hashlib.sha256(b"tokenvalue").hexdigest()
    assert [(g.bucket, g.permission) for g in key.grants] == [("b", "read")]
    assert calls[0][2]["json"] == {"name": "bucket-cli-b-app", "policies": [_bucket_policy("b", [PERM_ITEM_READ])]}


def test_mark_owned_creates_deny_only_token():
    provider, calls = _provider({("POST", f"{BASE}/tokens"): {"result": {"id": "m", "value": "v"}}})
    provider.mark_owned(Bucket("b", "enam"))
    assert calls[0][2]["json"] == {
        "name": "bucket-cli-owner-b",
        "policies": [_bucket_policy("b", [PERM_ITEM_READ, PERM_ITEM_WRITE], effect="deny")],
    }


def test_owned_bucket_names_from_marker_tokens():
    tokens = [
        {"id": "1", "name": "bucket-cli-owner-b", "policies": [_bucket_policy("b", [PERM_ITEM_READ], effect="deny")]},
        {"id": "2", "name": "bucket-cli-owner-x-app", "policies": [_bucket_policy("owner-x", [PERM_ITEM_READ])]},
        {"id": "3", "name": "unrelated", "policies": []},
    ]
    provider, _ = _provider({("GET", f"{BASE}/tokens"): {"result": tokens, "result_info": {"total_pages": 1}}})
    assert provider.owned_bucket_names() == {"b"}


def test_list_keys_follows_pages_and_filters_by_bucket():
    pages = {
        1: {
            "result": [{"id": "1", "name": "a", "policies": [_bucket_policy("b", [PERM_ITEM_READ])]}],
            "result_info": {"total_pages": 2},
        },
        2: {
            "result": [{"id": "2", "name": "c", "policies": [_bucket_policy("c", [PERM_ITEM_READ])]}],
            "result_info": {"total_pages": 2},
        },
    }
    provider, calls = _provider({("GET", f"{BASE}/tokens"): lambda params: pages[params["page"]]})
    assert [k.access_key for k in provider.list_keys("b")] == ["1"]
    assert len(calls) == 2


def test_create_bucket_sends_location_hint_and_maps_existing_name():
    provider, calls = _provider(
        {("POST", f"{BASE}/r2/buckets"): {"result": {"name": "b", "location": "WEUR", "creation_date": "2026-12-08T00:00:00Z"}}}
    )
    bucket = provider.create_bucket("b", "weur")
    assert (bucket.name, bucket.region) == ("b", "weur")
    assert calls[0][2]["json"] == {"name": "b", "locationHint": "weur"}

    provider, _ = _provider({("POST", f"{BASE}/r2/buckets"): CloudflareError("exists", 409, [10004])})
    with pytest.raises(BucketExistsError):
        provider.create_bucket("b", "weur")


def test_get_missing_bucket_is_none():
    provider, _ = _provider({("GET", f"{BASE}/r2/buckets/nope"): CloudflareError("missing", 404, [10006])})
    assert provider.get_bucket("nope") is None


def test_list_buckets_follows_cursor_and_looks_up_locations():
    pages = {
        None: {"result": {"buckets": [{"name": "b2"}, {"name": "b1"}]}, "result_info": {"cursor": "c1"}},
        "c1": {"result": {"buckets": [{"name": "b3"}]}, "result_info": {"total_count": 3}},
    }
    routes = {("GET", f"{BASE}/r2/buckets"): lambda params: pages[params.get("cursor")]}
    for name, location in (("b1", "ENAM"), ("b2", "WEUR"), ("b3", "APAC")):
        routes[("GET", f"{BASE}/r2/buckets/{name}")] = {"result": {"name": name, "location": location}}
    provider, _ = _provider(routes)
    assert [(b.name, b.region) for b in provider.list_buckets()] == [("b1", "enam"), ("b2", "weur"), ("b3", "apac")]


def test_account_discovered_when_not_configured():
    provider, _ = _provider({("GET", f"{API_BASE}/accounts"): {"result": [{"id": "found", "name": "Mine"}]}}, account_id=None)
    assert provider.saved_config() == {"account-id": "found"}
    assert provider.endpoint_url("enam") == "https://found.r2.cloudflarestorage.com"


def test_several_accounts_need_account_id():
    accounts = {"result": [{"id": "a", "name": "A"}, {"id": "b", "name": "B"}]}
    provider, _ = _provider({("GET", f"{API_BASE}/accounts"): accounts}, account_id=None)
    with pytest.raises(ProviderError, match="account-id"):
        provider.account_id


def test_check_auth_reports_missing_permission():
    own = {"id": "me", "policies": [{"effect": "allow", "permission_groups": [{"name": "Workers R2 Storage Write"}]}]}
    provider, _ = _provider(
        {("GET", f"{BASE}/tokens/verify"): {"result": {"id": "me"}}, ("GET", f"{BASE}/tokens/me"): {"result": own}}
    )
    with pytest.raises(ProviderError, match="Account API Tokens Write"):
        provider.check_auth()


def test_check_auth_recognizes_user_token():
    provider, _ = _provider(
        {
            ("GET", f"{BASE}/tokens/verify"): CloudflareError("invalid", 401, [1000]),
            ("GET", f"{API_BASE}/user/tokens/verify"): {"result": {"id": "u"}},
        }
    )
    with pytest.raises(ProviderError, match="user API token"):
        provider.check_auth()


def test_applications_sign_with_auto_region():
    provider, _ = _provider({})
    assert provider.signing_region("enam") == "auto"

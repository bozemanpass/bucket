import json
import re
from datetime import datetime, timezone
from urllib.parse import unquote

import pytest

from bucket.provider import Bucket, BucketExistsError, BucketNotEmptyError, CorsRule, Grant, ProviderError
from bucket.provider import ALLOW_ALL_CORS_RULES
from bucket.providers import gcp
from bucket.providers.gcp import GcpError, GcpProvider

REGION = "us-west1"
MINE = Bucket("mine", REGION)


class FakeGoogle:
    """The parts of Google's storage and IAM APIs the provider uses. Lists are served one item to a page."""

    def __init__(self):
        self.accounts, self.hmac_keys, self.buckets, self.policies, self.objects = {}, {}, {}, {}, {}
        self.stale_accounts = None  # What the list of accounts shows, if it is out of date
        self.now = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
        self.calls = []
        self.failures = []  # (method, URL pattern, error) to raise once each, in order

    def add_bucket(self, name, **settings):
        self.buckets[name] = {"name": name, "location": "US-WEST1", **settings}
        self.policies[name] = {"etag": "0", "bindings": [{"role": "roles/storage.admin", "members": ["user:me"]}]}
        self.objects[name] = []

    def add_hmac_key(self, email):
        access_id = f"GOOG{len(self.calls)}"
        self.hmac_keys[access_id] = {
            "accessId": access_id,
            "serviceAccountEmail": email,
            "state": "ACTIVE",
            "timeCreated": self.now,
        }
        return access_id

    def request(self, method, url, params=None, json=None):
        params = params or {}
        self.calls.append((method, url))
        for failure in self.failures:
            if failure[0] == method and re.search(failure[1], url):
                self.failures.remove(failure)
                raise failure[2]
        if url.startswith(gcp.IAM_API):
            return self._iam(method, url, params, json)
        path = [unquote(p) for p in url.removeprefix(gcp.STORAGE_API).strip("/").split("/")]
        if path[0] == "projects":
            return self._hmac(method, path[3:], params, json)
        return self._storage(method, path[1:], params, json)

    @staticmethod
    def _page(key, items, params):
        start = int(params.get("pageToken") or 0)
        page = {key: items[start : start + 1]} if items else {}
        return {**page, "nextPageToken": str(start + 1)} if start + 1 < len(items) else page

    def _iam(self, method, url, params, body):
        email = url.partition("/serviceAccounts/")[2]
        if method == "GET" and email:
            if email not in self.accounts:
                raise GcpError("no such account", status=404)
            return self.accounts[email]
        if method == "GET":
            listed = self.accounts if self.stale_accounts is None else self.stale_accounts
            return self._page("accounts", list(listed.values()), params)
        if method == "POST":
            assert 6 <= len(body["accountId"]) <= 30 and len(body["serviceAccount"]["displayName"]) <= 100
            account = {"email": f"{body['accountId']}@proj.iam.gserviceaccount.com", **body["serviceAccount"]}
            self.accounts[account["email"]] = account
            return account
        del self.accounts[email]
        self.hmac_keys = {i: k for i, k in self.hmac_keys.items() if k["serviceAccountEmail"] != email}
        return {}

    def _hmac(self, method, path, params, body):
        if not path and method == "GET":
            return self._page("items", list(self.hmac_keys.values()), params)
        if not path:
            return {"metadata": self.hmac_keys[self.add_hmac_key(params["serviceAccountEmail"])], "secret": "secret"}
        key = self.hmac_keys[path[0]]
        if method == "PUT":
            key.update(body)
        elif method == "DELETE":
            assert key["state"] == "INACTIVE", "Google refuses to delete an active key"
            del self.hmac_keys[path[0]]
        return key

    def _storage(self, method, path, params, body):
        if not path:
            if method == "GET":
                return self._page("items", list(self.buckets.values()), params)
            if body["name"] in self.buckets:
                raise GcpError("taken", status=409)
            self.add_bucket(**{**body, "location": body["location"].upper()})
            return self.buckets[body["name"]]
        name = path[0]
        if name not in self.buckets:
            raise GcpError("no such bucket", status=404)
        if path[1:] == ["iam"]:
            if method == "PUT":
                self.policies[name] = json.loads(json.dumps(body))
            return json.loads(json.dumps(self.policies[name]))
        if path[1:] == ["o"]:
            # A page of objects starts after the last one of the page before, even if that has been deleted.
            after = params.get("pageToken") or ""
            live = [o for o in self.objects[name] if o["name"] > after and (params.get("versions") or not o.get("old"))]
            return {"items": live[:1], **({"nextPageToken": live[0]["name"]} if len(live) > 1 else {})}
        if path[1:2] == ["o"]:
            self.objects[name] = [o for o in self.objects[name] if (o["name"], o["generation"]) != (path[2], params["generation"])]
            return {}
        if method == "PATCH":
            self.buckets[name].update(body)
        elif method == "DELETE":
            if self.objects[name]:
                raise GcpError("not empty", status=409)
            del self.buckets[name]
            return {}
        return self.buckets[name]


@pytest.fixture
def google():
    fake = FakeGoogle()
    fake.add_bucket("mine")
    return fake


@pytest.fixture
def provider(google, tmp_path, monkeypatch):
    key_file = tmp_path / "key.json"
    key_file.write_text(json.dumps({"type": "service_account", "project_id": "proj"}))
    provider = GcpProvider({"credentials-file": str(key_file), "region": REGION})
    provider._request = google.request
    provider._wait_until_usable = lambda key, bucket: None
    clock = [0.0]
    monkeypatch.setattr(gcp.time, "sleep", lambda seconds: clock.__setitem__(0, clock[0] + seconds))
    monkeypatch.setattr(gcp.time, "monotonic", lambda: clock[0])
    return provider


def roles_of(google, bucket_name):
    """The roles of the service accounts in a bucket's policy."""
    return {b["role"] for b in google.policies[bucket_name]["bindings"] if b["members"][0].startswith("serviceAccount:")}


def test_setup_script_role_cannot_take_over_the_project():
    granted = {
        prefix + action.partition(".")[2]
        for variable, prefix in (("b", "storage.buckets."), ("h", "storage.hmacKeys."), ("a", "iam.serviceAccounts."))
        for action in re.findall(rf"\${variable}\.\w+", gcp.SETUP_SCRIPT)
    } | set(re.findall(r"storage\.objects\.\w+", gcp.SETUP_SCRIPT))
    assert {p for p in granted if p.startswith("iam.")} == {
        f"iam.serviceAccounts.{action}" for action in ("create", "delete", "get", "list")
    }
    assert "storage.buckets.setIamPolicy" in granted and "storage.hmacKeys.create" in granted


@pytest.mark.parametrize("permission, role", [("read", "objectViewer"), ("readwrite", "objectUser")])
def test_create_key_is_limited_to_bucket(provider, google, permission, role):
    google.add_bucket("other")
    key = provider.create_key("bucket-cli-mine-app", MINE, permission)
    assert key.secret_key == "secret" and key.grants == [Grant("mine", permission)]
    assert roles_of(google, "mine") == {f"roles/storage.{role}", "roles/storage.legacyBucketReader"}
    assert roles_of(google, "other") == set()
    assert [(k.access_key, k.name, k.grants) for k in provider.list_keys("mine")] == [(key.access_key, key.name, key.grants)]
    assert provider.list_keys("other") == []


def test_revoking_a_key_removes_every_trace_of_it(provider, google):
    before = json.dumps(google.policies["mine"])
    lost = provider.create_key("bucket-cli-mine-app", MINE, "readwrite")
    new = provider.create_key("bucket-cli-mine-app", MINE, "readwrite")
    provider.delete_key(lost.access_key)
    assert [k.access_key for k in provider.list_keys()] == [new.access_key]
    provider.delete_key(new.access_key)
    assert google.accounts == {} and google.hmac_keys == {}
    assert json.dumps(google.policies["mine"]) == before


def test_key_can_be_revoked_after_its_bucket_is_gone(provider, google):
    key = provider.create_key("bucket-cli-mine-app", MINE, "readwrite")
    provider.delete_bucket(MINE)
    assert [k.grants for k in provider.list_keys()] == [[Grant("mine", "none")]]
    provider.delete_key(key.access_key)
    assert google.accounts == {}


def test_waits_for_google_to_learn_of_the_account_and_retries_policy_conflicts(provider, google):
    google.failures = [
        ("PUT", "/b/mine/iam", GcpError("Service account x does not exist.", status=400)),
        ("PUT", "/b/mine/iam", GcpError("conflict", status=412)),
        ("POST", "/hmacKeys", GcpError("Service account not found", status=404)),
    ]
    provider.create_key("bucket-cli-mine-app", MINE, "read")
    assert google.failures == []
    assert [k.grants for k in provider.list_keys("mine")] == [[Grant("mine", "read")]]


def test_failure_to_create_key_leaves_nothing(provider, google):
    google.failures = [
        ("POST", "/hmacKeys", GcpError("violates constraint constraints/iam.disableServiceAccountKeyCreation", status=412))
    ]
    with pytest.raises(ProviderError, match="organization administrator"):
        provider.create_key("bucket-cli-mine-app", MINE, "read")
    assert google.accounts == {} and roles_of(google, "mine") == set()


def test_changed_access_is_not_described_as_ours(provider, google):
    provider.create_key("bucket-cli-mine-app", MINE, "read")
    (email,) = google.accounts
    google.policies["mine"]["bindings"].append({"role": "roles/storage.admin", "members": [f"serviceAccount:{email}"]})
    assert provider.list_keys("mine")[0].grants == [Grant("mine", "other")]


def test_revoking_a_key_made_elsewhere_keeps_its_account(provider, google):
    email = "web-app@proj.iam.gserviceaccount.com"
    google.accounts[email] = {"email": email, "displayName": "Web app"}
    foreign = google.add_hmac_key(email)
    assert [(k.access_key, k.name, k.grants) for k in provider.list_keys()] == [(foreign, email, [Grant("", "unknown")])]
    assert provider.list_keys("mine") == []
    provider.delete_key(foreign)
    assert google.hmac_keys == {} and email in google.accounts


def test_revoked_key_still_listed_by_google_is_left_out(provider, google):
    google.add_hmac_key("bucket-cli-0123456789abcdef@proj.iam.gserviceaccount.com")
    assert provider.list_keys() == []


def test_new_key_is_found_before_google_lists_its_account(provider, google):
    google.stale_accounts = {}
    key = provider.create_key("bucket-cli-mine-app", MINE, "readwrite")
    assert [(k.access_key, k.grants) for k in provider.list_keys("mine")] == [(key.access_key, [Grant("mine", "readwrite")])]
    provider.delete_key(key.access_key)
    assert google.accounts == {} and google.hmac_keys == {} and roles_of(google, "mine") == set()


def test_new_account_that_google_sometimes_misses_is_still_found_and_deleted(provider, google):
    key = provider.create_key("bucket-cli-mine-app", MINE, "readwrite")
    google.stale_accounts = {}
    missing = GcpError("Unknown service account", status=404)
    google.failures = [("GET", "/serviceAccounts/", missing)] * 3
    assert [k.access_key for k in provider.list_keys("mine")] == [key.access_key]
    google.failures = [("GET", "/serviceAccounts/", missing)] * 3 + [("DELETE", "/serviceAccounts/", missing)]
    provider.delete_key(key.access_key)
    assert google.accounts == {} and google.hmac_keys == {} and roles_of(google, "mine") == set()


def test_key_is_deleted_even_if_its_account_is_never_found(provider, google):
    access_key = google.add_hmac_key("bucket-cli-0123456789abcdef@proj.iam.gserviceaccount.com")
    provider.delete_key(access_key)
    assert google.hmac_keys == {}


def test_failure_to_revoke_is_reported(provider, google):
    access_key = google.add_hmac_key("bucket-cli-0123456789abcdef@proj.iam.gserviceaccount.com")
    google.failures = [("PUT", "/hmacKeys/", GcpError("denied", status=403))]
    with pytest.raises(GcpError, match="denied"):
        provider.delete_key(access_key)


@pytest.mark.parametrize("still_listed, still_found", [(True, False), (False, True)])
def test_revoked_key_is_left_out_while_google_catches_up(provider, google, still_listed, still_found):
    key = provider.create_key("bucket-cli-mine-app", MINE, "readwrite")
    accounts, hmac_keys = dict(google.accounts), dict(google.hmac_keys)
    provider.delete_key(key.access_key)
    google.hmac_keys = hmac_keys
    google.stale_accounts = accounts if still_listed else {}
    google.accounts = accounts if still_found else {}
    assert provider.list_keys() == []


def test_key_that_lost_its_access_is_still_listed(provider, google):
    key = provider.create_key("bucket-cli-mine-app", MINE, "readwrite")
    google.policies["mine"]["bindings"] = []
    assert [(k.access_key, k.grants) for k in provider.list_keys("mine")] == [(key.access_key, [Grant("mine", "none")])]


def test_key_whose_description_was_changed_is_still_listed(provider, google):
    key = provider.create_key("bucket-cli-mine-app", MINE, "read")
    (account,) = google.accounts.values()
    account["description"] = "something else"
    assert [(k.name, k.grants) for k in provider.list_keys()] == [(key.name, [Grant("", "unknown")])]
    provider.delete_key(key.access_key)
    assert google.accounts == {}


def test_create_bucket_settings(provider, google):
    assert provider.create_bucket("new", REGION) == Bucket("new", REGION)
    settings = google.buckets["new"]
    assert settings["softDeletePolicy"] == {"retentionDurationSeconds": 0}
    assert settings["iamConfiguration"]["publicAccessPrevention"] == "enforced"
    assert [(b.name, b.region) for b in provider.list_buckets()] == [("mine", REGION), ("new", REGION)]
    assert provider.owned_bucket_names() == {"new"}
    with pytest.raises(BucketExistsError, match="already taken"):
        provider.create_bucket("new", REGION)


def test_delete_bucket_with_contents(provider, google):
    google.objects["mine"] = [{"name": f"dir/a b{i}?", "generation": str(i), "size": "5", "old": i == 2} for i in range(3)]
    usage = provider.bucket_usage(MINE)
    assert (usage.objects, usage.size_bytes) == (2, 10)
    with pytest.raises(BucketNotEmptyError):
        provider.delete_bucket(MINE)
    provider.delete_bucket(MINE, delete_contents=True)
    assert google.buckets == {}


def test_delete_bucket_explains_old_versions(provider, google):
    google.objects["mine"] = [{"name": "a", "generation": "1", "old": True}]
    with pytest.raises(BucketNotEmptyError, match="old versions"):
        provider.delete_bucket(MINE)


@pytest.mark.parametrize(
    "rule, read_back",
    [
        (ALLOW_ALL_CORS_RULES[0], ALLOW_ALL_CORS_RULES[0]),
        # Google doesn't keep the two kinds of header apart.
        (
            CorsRule(["https://a.example"], ["GET"], ["Content-Type"], ["ETag"], 60),
            CorsRule(["https://a.example"], ["GET"], ["Content-Type", "ETag"], ["Content-Type", "ETag"], 60),
        ),
        (CorsRule(["*"], ["GET"]), CorsRule(["*"], ["GET"])),
    ],
)
def test_cors(provider, rule, read_back):
    provider.set_cors(MINE, [rule])
    assert provider.get_cors(MINE) == [read_back]
    provider.delete_cors(MINE)
    assert provider.get_cors(MINE) == []


@pytest.mark.parametrize("name, valid", [("my-backups", True), ("goog-x", False), ("my-google-x", False), ("My_Bucket", False)])
def test_bucket_name_rules(provider, name, valid):
    assert (provider.validate_bucket_name(name) is None) is valid


def test_key_name_length_limit(provider):
    assert provider.validate_key_name("x" * 100) is None
    assert "100" in provider.validate_key_name("x" * 101)


def test_check_auth_explains_missing_permissions(provider, google):
    google.failures = [("GET", "/hmacKeys", GcpError("denied", status=403))]
    with pytest.raises(ProviderError, match="setup script"):
        provider.check_auth()

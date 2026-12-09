import json
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest
from botocore.exceptions import ClientError

from bucket.provider import Bucket, BucketExistsError, Grant, ProviderError
from bucket.providers import aws, s3
from bucket.providers.aws import OWNER_TAG, PERMISSIONS_BOUNDARY, SETUP_SCRIPT, AwsProvider

REGION = "us-west-2"
MINE = Bucket("mine", REGION)
NOW = datetime(2026, 1, 1, tzinfo=timezone.utc)


def _client_error(code, operation="Op"):
    return ClientError({"Error": {"Code": code, "Message": ""}}, operation)


class NoSuchEntity(ClientError):
    def __init__(self):
        super().__init__({"Error": {"Code": "NoSuchEntity"}}, "Op")


class EntityAlreadyExists(ClientError):
    def __init__(self):
        super().__init__({"Error": {"Code": "EntityAlreadyExists"}}, "Op")


class LimitExceeded(ClientError):
    def __init__(self):
        super().__init__({"Error": {"Code": "LimitExceeded"}}, "Op")


class FakeIam:
    """The parts of IAM the provider uses, refusing what the setup script's policy would."""

    exceptions = SimpleNamespace(
        NoSuchEntityException=NoSuchEntity, EntityAlreadyExistsException=EntityAlreadyExists, LimitExceededException=LimitExceeded
    )

    def __init__(self):
        self.users = {}
        self.count = 0

    def add_user(self, name, path="/", keys=0):
        self.users[name] = {"UserName": name, "Path": path, "policies": {}, "keys": []}
        return [self._add_key(name)["AccessKeyId"] for _ in range(keys)]

    def _add_key(self, name):
        self.count += 1
        key = {"AccessKeyId": f"AKIA{self.count}", "CreateDate": NOW}
        self.users[name]["keys"].append(key)
        return key

    def _issued(self, name):
        # IAM reports a missing user as missing only to someone who may look at it.
        if name in self.users and not self.users[name]["Path"].startswith("/bucket-cli/"):
            raise _client_error("AccessDenied")
        if name not in self.users:
            raise NoSuchEntity()
        return self.users[name]

    def create_user(self, Path, UserName, PermissionsBoundary):
        if not Path.startswith("/bucket-cli/") or PermissionsBoundary != PERMISSIONS_BOUNDARY:
            raise _client_error("AccessDenied")
        if UserName in self.users:
            raise EntityAlreadyExists()
        self.add_user(UserName, Path)

    def get_user(self, UserName):
        return {"User": self._issued(UserName)}

    def delete_user(self, UserName):
        user = self._issued(UserName)
        assert not user["keys"] and not user["policies"], "IAM refuses to delete a user that still has these"
        del self.users[UserName]

    def put_user_policy(self, UserName, PolicyName, PolicyDocument):
        self._issued(UserName)["policies"][PolicyName] = json.loads(PolicyDocument)

    def get_user_policy(self, UserName, PolicyName):
        policies = self._issued(UserName)["policies"]
        if PolicyName not in policies:
            raise NoSuchEntity()
        return {"PolicyDocument": policies[PolicyName]}

    def delete_user_policy(self, UserName, PolicyName):
        if self._issued(UserName)["policies"].pop(PolicyName, None) is None:
            raise NoSuchEntity()

    def create_access_key(self, UserName):
        if len(self._issued(UserName)["keys"]) == 2:
            raise LimitExceeded()
        return {"AccessKey": {**self._add_key(UserName), "SecretAccessKey": "secret"}}

    def list_access_keys(self, UserName):
        if UserName not in self.users:
            raise NoSuchEntity()
        return {"AccessKeyMetadata": list(self.users[UserName]["keys"])}

    def delete_access_key(self, UserName, AccessKeyId):
        user = self._issued(UserName)
        user["keys"] = [k for k in user["keys"] if k["AccessKeyId"] != AccessKeyId]

    def get_access_key_last_used(self, AccessKeyId):
        return {"UserName": next(n for n, u in self.users.items() if AccessKeyId in [k["AccessKeyId"] for k in u["keys"]])}

    def get_paginator(self, operation):
        assert operation == "list_users"
        # One user to a page.
        return SimpleNamespace(
            paginate=lambda PathPrefix: [{"Users": [u]} for u in list(self.users.values()) if u["Path"].startswith(PathPrefix)]
        )


@pytest.fixture
def iam():
    return FakeIam()


@pytest.fixture
def provider(iam):
    provider = AwsProvider({"access-key-id": "AKIA0", "secret-access-key": "secret", "region": REGION})
    provider._clients["iam"] = iam
    provider._wait_until_usable = lambda key, bucket: None
    return provider


def test_setup_script_requires_the_boundary_the_provider_sets():
    policy = json.loads(SETUP_SCRIPT.split("policy='")[1].split("'\n")[0])
    statements = {s["Sid"]: s for s in policy["Statement"]}
    issue = statements["IssueKeysThatCanOnlyUseS3"]
    assert issue["Condition"] == {"StringEquals": {"iam:PermissionsBoundary": PERMISSIONS_BOUNDARY}}
    # Everything that changes IAM is confined to the tool's own users.
    for statement in statements.values():
        if statement["Resource"] == "*":
            actions = statement["Action"] if isinstance(statement["Action"], list) else [statement["Action"]]
            assert all(a.startswith(("s3:", "iam:List", "iam:Get")) for a in actions)
        else:
            assert statement["Resource"] == f"arn:aws:iam::*:user{aws.USER_PATH}*"


@pytest.mark.parametrize("permission, can_write", [("read", False), ("readwrite", True)])
def test_create_key_is_limited_to_bucket(provider, iam, permission, can_write):
    key = provider.create_key("bucket-cli-mine-app", MINE, permission)
    assert key.secret_key == "secret" and key.grants == [Grant("mine", permission)]
    user = iam.users["bucket-cli-mine-app"]
    assert user["Path"] == "/bucket-cli/mine/"
    (policy,) = user["policies"].values()
    assert {s["Resource"] for s in policy["Statement"]} == {"arn:aws:s3:::mine", "arn:aws:s3:::mine/*"}
    assert ("s3:PutObject" in json.dumps(policy)) is can_write
    assert [(k.access_key, k.name, k.grants) for k in provider.list_keys("mine")] == [(key.access_key, key.name, key.grants)]


def test_replacement_key_with_same_name(provider, iam):
    lost = provider.create_key("bucket-cli-mine-app", MINE, "readwrite")
    new = provider.create_key("bucket-cli-mine-app", MINE, "readwrite")
    assert {k.access_key for k in provider.list_keys("mine")} == {lost.access_key, new.access_key}
    with pytest.raises(ProviderError, match="Revoke one"):
        provider.create_key("bucket-cli-mine-app", MINE, "readwrite")
    provider.delete_key(lost.access_key)
    assert [k.access_key for k in provider.list_keys("mine")] == [new.access_key]
    provider.delete_key(new.access_key)
    assert iam.users == {}


def test_key_with_same_name_but_different_access_is_refused(provider):
    provider.create_key("bucket-cli-mine-app", MINE, "read")
    with pytest.raises(ProviderError, match="--key-label"):
        provider.create_key("bucket-cli-mine-app", MINE, "readwrite")
    assert [k.grants for k in provider.list_keys("mine")] == [[Grant("mine", "read")]]


def test_same_key_name_for_different_buckets_is_refused(provider):
    # Bucket "a" with label "b-app", and bucket "a-b" with label "app".
    provider.create_key("bucket-cli-a-b-app", Bucket("a", REGION), "readwrite")
    with pytest.raises(ProviderError, match="something else"):
        provider.create_key("bucket-cli-a-b-app", Bucket("a-b", REGION), "readwrite")


def test_user_left_without_a_policy_is_completed(provider, iam):
    iam.add_user("bucket-cli-mine-app", "/bucket-cli/mine/")
    provider.create_key("bucket-cli-mine-app", MINE, "read")
    assert [k.grants for k in provider.list_keys("mine")] == [[Grant("mine", "read")]]


def test_failure_to_create_key_leaves_no_user(provider, iam):
    def fail(UserName):
        raise _client_error("ServiceFailure")

    iam.create_access_key = fail
    with pytest.raises(ClientError):
        provider.create_key("bucket-cli-mine-app", MINE, "read")
    assert iam.users == {}


def test_other_users_are_listed_but_never_changed(provider, iam):
    (foreign,) = iam.add_user("alice", keys=1)
    iam.add_user("no-keys")
    assert [(k.access_key, k.name, k.grants) for k in provider.list_keys()] == [(foreign, "alice", [Grant("", "unknown")])]
    assert provider.list_keys("mine") == []
    with pytest.raises(ProviderError, match="alice"):
        provider.delete_key(foreign)
    # Nor would they be if the config file held a key that could change them.
    iam._issued = lambda name: iam.users[name]
    with pytest.raises(ProviderError, match="alice"):
        provider.delete_key(foreign)
    assert len(iam.users["alice"]["keys"]) == 1


def test_changed_policy_is_not_described_as_ours(provider, iam):
    provider.create_key("bucket-cli-mine-app", MINE, "read")
    iam.users["bucket-cli-mine-app"]["policies"][aws.USER_POLICY_NAME] = {"Statement": []}
    assert provider.list_keys("mine")[0].grants == [Grant("mine", "other")]


class FakeS3:
    def __init__(self, error=None, tags=None):
        self.error, self.tags, self.created = error, tags or {}, []

    def create_bucket(self, **kwargs):
        if self.error:
            raise self.error
        self.created.append(kwargs)

    def get_bucket_tagging(self, Bucket):
        answer = self.tags[Bucket]
        if isinstance(answer, Exception):
            raise answer
        return {"TagSet": answer}


@pytest.mark.parametrize("region, location", [("us-east-1", {}), (REGION, {"LocationConstraint": REGION})])
def test_create_bucket_tags_it(provider, region, location):
    fake = provider._clients["s3", region] = FakeS3()
    provider.create_bucket("mine", region)
    assert fake.created == [{"Bucket": "mine", "CreateBucketConfiguration": {"Tags": [OWNER_TAG], **location}}]


@pytest.mark.parametrize("code, message", [("BucketAlreadyExists", "already taken"), ("BucketAlreadyOwnedByYou", "already have")])
def test_create_bucket_maps_taken_name(provider, code, message):
    provider._clients["s3", REGION] = FakeS3(error=_client_error(code))
    with pytest.raises(BucketExistsError, match=message):
        provider.create_bucket("mine", REGION)


def test_owned_bucket_names_from_tags(provider):
    tags = {
        "mine": [{"Key": "team", "Value": "x"}, OWNER_TAG],
        "other": [{"Key": "team", "Value": "x"}],
        "untagged": _client_error("NoSuchTagSet"),
        "locked": _client_error("AccessDenied"),
    }
    provider._clients["s3", REGION] = FakeS3(tags=tags)
    provider.list_buckets = lambda: [Bucket(n, REGION) for n in tags]
    assert provider.owned_bucket_names() == {"mine"}


@pytest.mark.parametrize(
    "name, valid", [("my-backups", True), ("sthree-x", False), ("xn--abc", False), ("backups-an", False), ("My_Bucket", False)]
)
def test_bucket_name_rules(provider, name, valid):
    assert (provider.validate_bucket_name(name) is None) is valid


def test_key_name_length_limit(provider):
    assert provider.validate_key_name("x" * 64) is None
    assert "64" in provider.validate_key_name("x" * 65)


def _sts(arn=None, error=None):
    def get_caller_identity():
        if error:
            raise error
        return {"Arn": arn}

    return SimpleNamespace(get_caller_identity=get_caller_identity)


def test_check_auth_refuses_root_key(provider):
    provider._clients["sts"] = _sts(arn="arn:aws:iam::123456789012:root")
    with pytest.raises(ProviderError, match="root user"):
        provider.check_auth()


@pytest.mark.parametrize(
    "code, message",
    [("InvalidClientTokenId", "wait a minute"), ("SignatureDoesNotMatch", "secret"), ("AccessDenied", "setup script")],
)
def test_check_auth_explains_errors(provider, code, message):
    provider._clients["sts"] = _sts(error=_client_error(code))
    with pytest.raises(ProviderError, match=message):
        provider.check_auth()


def test_wait_until_key_usable_needs_successes_in_a_row(monkeypatch):
    results = [_client_error("InvalidAccessKeyId"), None, _client_error("AccessDenied"), None, None, None]
    monkeypatch.setattr(s3.time, "sleep", lambda seconds: None)

    def list_objects_v2(**kwargs):
        result = results.pop(0)
        if result:
            raise result

    s3.wait_until_key_usable(SimpleNamespace(list_objects_v2=list_objects_v2), "mine", "AWS", timeout=60, successes=3)
    assert results == []

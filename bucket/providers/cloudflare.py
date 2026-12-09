"""Cloudflare R2.

Buckets and their CORS rules are managed through the Cloudflare API with the
account API token. Access keys are Cloudflare API tokens too: a token limited to
one bucket's objects is an S3 key whose access key ID is the token's ID and whose
secret is the SHA-256 hash of the token's value. The same holds for the user's own
token, so this provider makes its S3 calls (listing and deleting objects, CORS)
with that, and needs no temporary key.
"""

import hashlib
import time

import requests

from bucket.config import require_key
from bucket.constants import OWNER_KEY_NAME_PREFIX
from bucket.di import d
from bucket.log import Spinner, debug, info
from bucket.provider import (
    PERMISSION_READ,
    PERMISSION_READWRITE,
    AccessKey,
    Bucket,
    BucketExistsError,
    Grant,
    ProviderError,
    StorageProvider,
)
from bucket.providers.s3 import S3BucketOps, make_s3_client

API_BASE = "https://api.cloudflare.com/client/v4"

# R2 location hints: where Cloudflare places a new bucket. All buckets in an account
# share one S3 endpoint, whatever their location.
LOCATIONS = {
    "wnam": "Western North America",
    "enam": "Eastern North America",
    "weur": "Western Europe",
    "eeur": "Eastern Europe",
    "apac": "Asia-Pacific",
    "oc": "Oceania",
}

# Cloudflare's permission groups for one bucket's objects, which make an API token into an S3 key.
PERM_ITEM_READ = "6a018a9f2fc74eb6b293b0c548f38b39"  # Workers R2 Storage Bucket Item Read
PERM_ITEM_WRITE = "2efd5506f9c8494dacb1fa10a3e7d5b6"  # Workers R2 Storage Bucket Item Write

# The account-wide permissions the user's token needs, by name as Cloudflare shows them.
REQUIRED_TOKEN_PERMISSIONS = ("Workers R2 Storage Write", "Account API Tokens Write")

# Cloudflare API error codes.
ERR_BUCKET_EXISTS = 10004
ERR_NO_SUCH_BUCKET = 10006
ERR_INVALID_TOKEN = 1000

# How long to wait for a new key to start working: it takes a few seconds after the API returns it.
KEY_PROPAGATION_TIMEOUT = 60
KEY_PROPAGATION_POLL_INTERVAL = 2
_KEY_NOT_READY_CODES = {"InvalidAccessKeyId", "SignatureDoesNotMatch", "AccessDenied", "Unauthorized", "Forbidden", "401", "403"}


class CloudflareError(ProviderError):
    def __init__(self, message, status=None, codes=()):
        super().__init__(message)
        self.status = status
        self.codes = set(codes)


def _s3_secret(token_value: str) -> str:
    return hashlib.sha256(token_value.encode()).hexdigest()


def _bucket_resource(account_id, bucket_name) -> str:
    return f"com.cloudflare.edge.r2.bucket.{account_id}_default_{bucket_name}"


def _bucket_from_json(obj) -> Bucket:
    return Bucket(name=obj["name"], region=(obj.get("location") or "").lower(), created=obj.get("creation_date") or "")


def _policy_resources(resources):
    """Resource names in a token policy. Resources may be nested, e.g. zones within an account."""
    for name, value in (resources or {}).items():
        yield name
        if isinstance(value, dict):
            yield from _policy_resources(value)


def _grants_from_policies(policies) -> list:
    """What a token may do in R2, as grants: per bucket, or with bucket "" for account-wide access."""
    grants = []
    for policy in policies or []:
        if policy.get("effect") != "allow":
            continue
        groups = policy.get("permission_groups") or []
        ids = {g.get("id") for g in groups}
        names = {g.get("name") for g in groups}
        for resource in _policy_resources(policy.get("resources")):
            if resource.startswith("com.cloudflare.edge.r2.bucket."):
                # The resource ends with <account>_<jurisdiction>_<bucket>; bucket names have no underscores.
                bucket = resource.rsplit("_", 1)[-1]
                if PERM_ITEM_WRITE in ids:
                    grants.append(Grant(bucket=bucket, permission=PERMISSION_READWRITE))
                elif PERM_ITEM_READ in ids:
                    grants.append(Grant(bucket=bucket, permission=PERMISSION_READ))
            elif resource.startswith("com.cloudflare.api.account."):
                if "Workers R2 Storage Write" in names:
                    grants.append(Grant(bucket="", permission=PERMISSION_READWRITE))
                elif "Workers R2 Storage Read" in names:
                    grants.append(Grant(bucket="", permission=PERMISSION_READ))
    return grants


def _key_from_json(obj) -> AccessKey:
    return AccessKey(
        access_key=obj["id"],
        name=obj.get("name") or "",
        grants=_grants_from_policies(obj.get("policies")),
        created=obj.get("issued_on") or "",
    )


class CloudflareProvider(S3BucketOps, StorageProvider):
    def __init__(self, provider_config):
        self._token = str(require_key(provider_config, "api-token", "cloudflare"))
        account_id = provider_config.get("account-id")
        self._account_id = str(account_id) if account_id else None
        self._session = requests.Session()
        self._session.headers.update({"Authorization": f"Bearer {self._token}", "Content-Type": "application/json"})
        self._token_id = None
        self._s3_client = None

    @property
    def provider_name(self) -> str:
        return "Cloudflare"

    # ---- Cloudflare API ----

    def _request(self, method, url, **kwargs) -> dict:
        if d.opt and d.opt.debug:
            debug(f"Cloudflare API: {method} {url} {kwargs.get('params') or ''}")
        try:
            response = self._session.request(method, url, timeout=60, **kwargs)
        except requests.RequestException as e:
            raise ProviderError(f"could not reach the Cloudflare API: {e}") from e
        try:
            body = response.json()
        except ValueError:
            body = {}
        if not response.ok or body.get("success") is False:
            errors = body.get("errors") or []
            message = "; ".join(f"{e.get('message')} [code {e.get('code')}]" for e in errors) or response.text[:300]
            path = url[len(API_BASE) :] if url.startswith(API_BASE) else url
            raise CloudflareError(
                f"Cloudflare API {method} {path} failed ({response.status_code}): {message}",
                status=response.status_code,
                codes=[e.get("code") for e in errors],
            )
        return body

    def _api(self, method, path, **kwargs):
        """Call an endpoint under the account, and return its result."""
        return self._request(method, f"{API_BASE}/accounts/{self.account_id}{path}", **kwargs).get("result")

    @property
    def account_id(self) -> str:
        if self._account_id is None:
            accounts = self._request("GET", f"{API_BASE}/accounts", params={"per_page": 50}).get("result") or []
            if not accounts:
                raise ProviderError("the API token can't see any Cloudflare account. Check that it is an account API token.")
            if len(accounts) > 1:
                listed = ", ".join(f"{a['id']} ({a.get('name')})" for a in accounts)
                raise ProviderError(
                    f"the API token can use several Cloudflare accounts: {listed}. Add 'account-id' to the cloudflare"
                    " section of the config file to choose one."
                )
            self._account_id = accounts[0]["id"]
        return self._account_id

    def saved_config(self) -> dict:
        return {"account-id": self.account_id}

    def check_auth(self):
        try:
            verified = self._api("GET", "/tokens/verify")
        except CloudflareError as e:
            if ERR_INVALID_TOKEN in e.codes and self._is_user_token():
                raise ProviderError(
                    "this is a user API token (made under My Profile), but bucket needs an account API token"
                    " (made under Manage Account, Account API Tokens). See the README."
                ) from e
            raise
        self._token_id = verified["id"]
        try:
            own = self._api("GET", f"/tokens/{self._token_id}")
        except CloudflareError as e:
            raise ProviderError(f"the API token can't manage API tokens: it needs the 'Account API Tokens Write' permission. {e}")
        allowed = [p for p in own.get("policies") or [] if p.get("effect") == "allow"]
        have = {g.get("name") for p in allowed for g in p.get("permission_groups") or []}
        missing = [p for p in REQUIRED_TOKEN_PERMISSIONS if p not in have]
        if missing:
            raise ProviderError(f"the API token is missing the permission(s): {', '.join(missing)}. See the README.")
        # Fails if R2 hasn't been enabled for the account.
        self._api("GET", "/r2/buckets", params={"per_page": 1})

    def _is_user_token(self) -> bool:
        try:
            self._request("GET", f"{API_BASE}/user/tokens/verify")
            return True
        except ProviderError:
            return False

    # ---- Access keys (API tokens) ----

    def _list_tokens(self) -> list:
        tokens = []
        page = 1
        while True:
            body = self._request("GET", f"{API_BASE}/accounts/{self.account_id}/tokens", params={"page": page, "per_page": 50})
            tokens.extend(body.get("result") or [])
            if page >= ((body.get("result_info") or {}).get("total_pages") or 1):
                return tokens
            page += 1

    def list_keys(self, bucket_name=None) -> list:
        keys = [_key_from_json(t) for t in self._list_tokens()]
        if bucket_name:
            keys = [k for k in keys if bucket_name in k.buckets()]
        return keys

    def delete_key(self, access_key):
        self._api("DELETE", f"/tokens/{access_key}")

    def _create_token(self, name, effect, bucket_name, permission_ids) -> dict:
        policy = {
            "effect": effect,
            "resources": {_bucket_resource(self.account_id, bucket_name): "*"},
            "permission_groups": [{"id": p} for p in permission_ids],
        }
        return self._api("POST", "/tokens", json={"name": name, "policies": [policy]})

    def create_key(self, name, bucket: Bucket, permission) -> AccessKey:
        permission_ids = [PERM_ITEM_READ] + ([PERM_ITEM_WRITE] if permission == PERMISSION_READWRITE else [])
        token = self._create_token(name, "allow", bucket.name, permission_ids)
        key = AccessKey(
            access_key=token["id"],
            name=token.get("name") or name,
            grants=[Grant(bucket=bucket.name, permission=permission)],
            created=token.get("issued_on") or "",
            secret_key=_s3_secret(token["value"]),
        )
        self._wait_until_usable(key, bucket)
        return key

    def _wait_until_usable(self, key: AccessKey, bucket: Bucket):
        """Wait until a new key works, so the settings printed for it can be used straight away. Never raises:
        the key's secret can't be shown again, so it must reach the user whatever happens here."""
        from botocore.exceptions import BotoCoreError, ClientError

        s3 = make_s3_client(self.endpoint_url(bucket.region), "auto", key.access_key, key.secret_key)
        deadline = time.monotonic() + KEY_PROPAGATION_TIMEOUT
        with Spinner("Waiting for Cloudflare to activate the access key", enabled=not (d.opt and d.opt.quiet)):
            while True:
                try:
                    s3.list_objects_v2(Bucket=bucket.name, MaxKeys=1)
                    return
                except ClientError as e:
                    code = str(e.response.get("Error", {}).get("Code"))
                    if code not in _KEY_NOT_READY_CODES:
                        info(f"Warning: could not check that the new access key works: {e}")
                        return
                    if d.opt and d.opt.debug:
                        debug(f"New key not active yet ({code}), retrying")
                except BotoCoreError as e:
                    info(f"Warning: could not check that the new access key works: {e}")
                    return
                if time.monotonic() > deadline:
                    info("Warning: the new access key isn't working yet. It should start working within a few minutes.")
                    return
                time.sleep(KEY_PROPAGATION_POLL_INTERVAL)

    # R2 has no bucket tags, so ownership is recorded with a marker token whose only policy
    # denies access to the bucket's objects. It can't be used for anything, and its value is
    # never kept.

    def mark_owned(self, bucket: Bucket):
        self._create_token(OWNER_KEY_NAME_PREFIX + bucket.name, "deny", bucket.name, [PERM_ITEM_READ, PERM_ITEM_WRITE])

    def unmark_owned(self, bucket_name):
        for key in self.list_keys():
            if key.is_owner_marker() and key.name == OWNER_KEY_NAME_PREFIX + bucket_name:
                self.delete_key(key.access_key)

    def owned_bucket_names(self) -> set:
        return {k.name[len(OWNER_KEY_NAME_PREFIX) :] for k in self.list_keys() if k.is_owner_marker()}

    # ---- S3 access, with the user's own token ----

    def _s3(self, region):
        if self._s3_client is None:
            if self._token_id is None:
                self._token_id = self._api("GET", "/tokens/verify")["id"]
            self._s3_client = make_s3_client(self.endpoint_url(region), "auto", self._token_id, _s3_secret(self._token))
        return self._s3_client

    # ---- Buckets ----

    def list_regions(self) -> list:
        return list(LOCATIONS)

    def region_descriptions(self) -> dict:
        return dict(LOCATIONS)

    def endpoint_url(self, region) -> str:
        return f"https://{self.account_id}.r2.cloudflarestorage.com"

    def signing_region(self, region) -> str:
        return "auto"

    def create_bucket(self, name, region) -> Bucket:
        try:
            result = self._api("POST", "/r2/buckets", json={"name": name, "locationHint": region})
        except CloudflareError as e:
            if ERR_BUCKET_EXISTS in e.codes:
                raise BucketExistsError(f'You already have a bucket named "{name}"') from e
            raise
        return _bucket_from_json(result)

    def get_bucket(self, name) -> Bucket:
        try:
            return _bucket_from_json(self._api("GET", f"/r2/buckets/{name}"))
        except CloudflareError as e:
            if ERR_NO_SUCH_BUCKET in e.codes:
                return None
            raise

    def list_buckets(self) -> list:
        """Every bucket in the account. The listing doesn't give a bucket's location, so each bucket is
        then looked up, in parallel."""
        from concurrent.futures import ThreadPoolExecutor

        names = []
        cursor = None
        while True:
            params = {"per_page": 1000}
            if cursor:
                params["cursor"] = cursor
            body = self._request("GET", f"{API_BASE}/accounts/{self.account_id}/r2/buckets", params=params)
            names.extend(b["name"] for b in (body.get("result") or {}).get("buckets") or [])
            # The last page has no cursor. Stop on a repeated one too, rather than loop forever.
            previous, cursor = cursor, (body.get("result_info") or {}).get("cursor")
            if not cursor or cursor == previous:
                break
        with ThreadPoolExecutor(max_workers=8) as pool:
            buckets = pool.map(self.get_bucket, names)
        # A bucket deleted between the listing and the lookup comes back as None.
        return sorted((b for b in buckets if b), key=lambda b: b.name)

    def first_bucket_notice(self) -> str:
        return (
            "Note: Cloudflare bills R2 by use: storage and requests beyond a monthly free allowance, with no charge"
            " for downloads. See https://developers.cloudflare.com/r2/pricing/"
        )

"""Backblaze B2.

One application key does everything: with it, this provider calls Backblaze's own
(native) API to create buckets and to issue, list and delete keys, and the S3 API for
the rest. The account's master application key won't do, because Backblaze's S3 API
doesn't accept it.

All of an account's buckets are in one region, chosen when the account was made.
"""

import re
import time

import requests

from bucket.config import require_key
from bucket.di import d
from bucket.log import debug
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

AUTHORIZE_URL = "https://api.backblazeb2.com/b2api/v4/b2_authorize_account"

# What the user's key must be able to do. A key made in the web console with access to
# all buckets and "Read and Write" has all of these.
REQUIRED_CAPABILITIES = (
    "listKeys",
    "writeKeys",
    "deleteKeys",
    "listBuckets",
    "readBuckets",
    "writeBuckets",
    "deleteBuckets",
    "listFiles",
    "readFiles",
    "writeFiles",
    "deleteFiles",
)

# What the keys issued for one bucket can do. listAllBucketNames is left out on purpose:
# without it a key can't make the S3 ListBuckets call, but with it the key would see the
# names of all the account's buckets.
READ_CAPABILITIES = ["listBuckets", "readBuckets", "listFiles", "readFiles"]
KEY_CAPABILITIES = {
    PERMISSION_READ: READ_CAPABILITIES,
    PERMISSION_READWRITE: READ_CAPABILITIES + ["writeFiles", "deleteFiles"],
}

# Metadata recording that this tool created a bucket.
OWNER_INFO = {"created-by": "bucket-cli"}

# B2 keeps every old version of a file unless told otherwise, and bills for them. This rule
# deletes old versions, including those of deleted files, after a day: the shortest time allowed.
KEEP_LAST_VERSION_RULE = {"fileNamePrefix": "", "daysFromHidingToDeleting": 1, "daysFromUploadingToHiding": None}

MAX_KEY_NAME_LENGTH = 100

# Backblaze sometimes answers that it is too busy, and expects clients to try again. How long to wait before each retry.
BUSY_STATUSES = (429, 503)
BUSY_RETRY_DELAYS = (1, 2, 4, 8, 16)

_s3_url_pattern = re.compile(r"^https://s3\.([a-z0-9-]+)\.backblazeb2\.com/?$")


class BackblazeError(ProviderError):
    def __init__(self, message, status=None, code=None):
        super().__init__(message)
        self.status = status
        self.code = code


def _permission(capabilities) -> str:
    """The nearest description of what a key may do with files. Keys made elsewhere can have any mix of capabilities."""
    can_read, can_write = "readFiles" in capabilities, "writeFiles" in capabilities
    if can_read and can_write:
        return PERMISSION_READWRITE
    if can_read:
        return PERMISSION_READ
    return "write" if can_write else "other"


def _key_from_json(obj, bucket_names) -> AccessKey:
    """bucket_names maps bucket IDs to names. A key can outlive its bucket, and then the ID stands in for the name."""
    permission = _permission(obj.get("capabilities") or [])
    # A key that isn't limited to certain buckets can use them all, shown as bucket "".
    buckets = [bucket_names.get(i, i) for i in obj.get("bucketIds") or []] or [""]
    return AccessKey(
        access_key=obj["applicationKeyId"],
        name=obj.get("keyName") or "",
        grants=[Grant(bucket=b, permission=permission) for b in buckets],
        secret_key=obj.get("applicationKey"),
    )


class BackblazeProvider(S3BucketOps, StorageProvider):
    def __init__(self, provider_config):
        self._key_id = str(require_key(provider_config, "key-id", "backblaze"))
        self._key = str(require_key(provider_config, "application-key", "backblaze"))
        self._session = requests.Session()
        self._authorization = None
        self._s3_client = None

    @property
    def provider_name(self) -> str:
        return "Backblaze"

    # ---- Backblaze native API ----

    def _request(self, method, url, **kwargs) -> dict:
        operation = url.rsplit("/", 1)[-1]
        if d.opt and d.opt.debug:
            debug(f"Backblaze API: {method} {url}")
        for delay in (*BUSY_RETRY_DELAYS, None):
            try:
                response = self._session.request(method, url, timeout=60, **kwargs)
            except requests.RequestException as e:
                raise ProviderError(f"could not reach the Backblaze API: {e}") from e
            if response.status_code not in BUSY_STATUSES or delay is None:
                break
            if d.opt and d.opt.debug:
                debug(f"Backblaze is busy ({response.status_code}), trying again in {delay}s")
            time.sleep(delay)
        try:
            body = response.json()
        except ValueError:
            body = {}
        if not response.ok:
            code = body.get("code")
            message = f"{body.get('message') or 'no details given'} [{code}]" if code else response.text[:300]
            raise BackblazeError(
                f"Backblaze API {operation} failed ({response.status_code}): {message}", status=response.status_code, code=code
            )
        return body

    def _authorize(self) -> dict:
        """Log in with the key, once per run. The answer says where to send API calls, and what the key can do."""
        if self._authorization is None:
            result = self._request("GET", AUTHORIZE_URL, auth=(self._key_id, self._key))
            if self._key_id == result["accountId"]:
                raise ProviderError(
                    "this is the account's master application key, which Backblaze's S3 API doesn't accept."
                    " Make a key with Add a New Application Key instead. See the README."
                )
            self._authorization = result
        return self._authorization

    def _storage_api(self) -> dict:
        return self._authorize()["apiInfo"]["storageApi"]

    def _api(self, operation, **params) -> dict:
        authorization = self._authorize()
        return self._request(
            "POST",
            f"{self._storage_api()['apiUrl']}/b2api/v4/{operation}",
            headers={"Authorization": authorization["authorizationToken"]},
            json=params,
        )

    def _account_api(self, operation, **params) -> dict:
        return self._api(operation, accountId=self._authorize()["accountId"], **params)

    def check_auth(self):
        allowed = self._storage_api().get("allowed") or {}
        if allowed.get("buckets") or allowed.get("namePrefix"):
            raise ProviderError("the application key is limited to certain buckets or files: it needs access to all buckets.")
        missing = [c for c in REQUIRED_CAPABILITIES if c not in (allowed.get("capabilities") or [])]
        if missing:
            raise ProviderError(
                f"the application key is missing the capabilities: {', '.join(missing)}."
                " Make a key with access to all buckets and the type of access Read and Write. See the README."
            )

    # ---- Access keys ----

    def _buckets_json(self, **params) -> list:
        return self._account_api("b2_list_buckets", **params).get("buckets") or []

    def list_keys(self, bucket_name=None) -> list:
        # "all" includes the kinds of bucket that Backblaze leaves out by default.
        bucket_names = {b["bucketId"]: b["bucketName"] for b in self._buckets_json(bucketTypes=["all"])}
        keys = []
        page = {}
        while True:
            result = self._account_api("b2_list_keys", maxKeyCount=1000, **page)
            keys.extend(_key_from_json(k, bucket_names) for k in result.get("keys") or [])
            if not result.get("nextApplicationKeyId"):
                break
            page = {"startApplicationKeyId": result["nextApplicationKeyId"]}
        if bucket_name:
            keys = [k for k in keys if bucket_name in k.buckets()]
        return keys

    def create_key(self, name, bucket: Bucket, permission) -> AccessKey:
        found = self._buckets_json(bucketName=bucket.name)
        if not found:
            raise ProviderError(f'no bucket named "{bucket.name}" found')
        bucket_id = found[0]["bucketId"]
        result = self._account_api("b2_create_key", keyName=name, capabilities=KEY_CAPABILITIES[permission], bucketIds=[bucket_id])
        return _key_from_json(result, {bucket_id: bucket.name})

    def delete_key(self, access_key):
        self._api("b2_delete_key", applicationKeyId=access_key)

    def validate_key_name(self, name) -> str:
        if len(name) > MAX_KEY_NAME_LENGTH:
            return (
                f'The access key\'s name, "{name}", would be {len(name)} characters long, and Backblaze allows'
                f" {MAX_KEY_NAME_LENGTH}. Use a shorter bucket name or key label"
            )
        return None

    # Ownership is recorded in the bucket's own metadata, which create_bucket sets and which
    # goes when the bucket does, so there is nothing more to do to mark or unmark one.

    def mark_owned(self, bucket: Bucket):
        pass

    def unmark_owned(self, bucket_name):
        pass

    def owned_bucket_names(self) -> set:
        return {b["bucketName"] for b in self._buckets_json() if OWNER_INFO.items() <= (b.get("bucketInfo") or {}).items()}

    # ---- Buckets ----

    def _s3(self, region):
        if self._s3_client is None:
            self._authorize()  # Explains the problem if this is the master key, which S3 would reject.
            self._s3_client = make_s3_client(self.endpoint_url(region), region, self._key_id, self._key)
        return self._s3_client

    def _region(self) -> str:
        url = self._storage_api()["s3ApiUrl"]
        match = _s3_url_pattern.match(url)
        if not match:
            raise ProviderError(f"could not tell the account's region from its S3 address, {url}")
        return match.group(1)

    def list_regions(self) -> list:
        return [self._region()]

    def endpoint_url(self, region) -> str:
        return f"https://s3.{region}.backblazeb2.com"

    def validate_bucket_name(self, name) -> str:
        problem = super().validate_bucket_name(name)
        if problem:
            return problem
        if len(name) < 6:
            return "Backblaze bucket names must be at least 6 characters long"
        if name.startswith("b2-"):
            return 'Backblaze bucket names can\'t start with "b2-"'
        return None

    def create_bucket(self, name, region) -> Bucket:
        try:
            self._account_api(
                "b2_create_bucket",
                bucketName=name,
                bucketType="allPrivate",
                bucketInfo=OWNER_INFO,
                lifecycleRules=[KEEP_LAST_VERSION_RULE],
            )
        except BackblazeError as e:
            if e.code == "duplicate_bucket_name":
                raise BucketExistsError(
                    f'The bucket name "{name}" is already taken. Bucket names are shared by all Backblaze customers,'
                    " so choose a more distinctive name."
                ) from e
            raise
        return Bucket(name=name, region=region)

    def list_buckets(self) -> list:
        # Over S3, because the native API doesn't give creation dates.
        region = self._region()
        buckets = []
        for b in self._s3(region).list_buckets().get("Buckets") or []:
            created = b.get("CreationDate")
            buckets.append(Bucket(name=b["Name"], region=region, created=created.isoformat() if created else ""))
        return sorted(buckets, key=lambda b: b.name)

    def first_bucket_notice(self) -> str:
        return (
            "Note: Backblaze bills B2 by use: storage beyond a free allowance, and downloads beyond three times the"
            " amount you store. See https://www.backblaze.com/cloud-storage/pricing"
        )

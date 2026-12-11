"""DigitalOcean Spaces.

DigitalOcean splits object storage across two APIs. Access keys are managed
through the regular DigitalOcean API, with the account's API token. Buckets
can only be created, listed and deleted through the S3 API, which needs a
Spaces access key instead. So, for its own S3 calls, this provider issues a
temporary full-access Spaces key with the API token, uses it, and deletes it
again when the command finishes. The only credential the user has to manage
is the API token.
"""

import time
import uuid
from datetime import datetime, timedelta, timezone

import requests

from bucket.config import require_key
from bucket.constants import OWNER_KEY_NAME_PREFIX, TEMP_KEY_NAME_PREFIX
from bucket.di import d
from bucket.log import Spinner, debug
from bucket.provider import (
    AccessKey,
    Bucket,
    BucketExistsError,
    Grant,
    ProviderError,
    StorageProvider,
)
from bucket.providers.s3 import S3BucketOps, make_s3_client

API_BASE = "https://api.digitalocean.com"

# Regions where Spaces is offered.
SPACES_REGIONS = ["nyc3", "sfo2", "sfo3", "ams3", "fra1", "lon1", "sgp1", "syd1", "blr1", "tor1", "atl1"]

# How long to wait for a newly issued Spaces key to start working: there is a
# short delay between the API returning a key and the S3 endpoints accepting it.
KEY_PROPAGATION_TIMEOUT = 90
KEY_PROPAGATION_POLL_INTERVAL = 3

# How long to go on trying to delete a key that DigitalOcean says it can't find, but still lists.
KEY_DELETE_TIMEOUT = 30

# Temporary keys older than this are assumed to be left over from a run that
# was killed before it could clean up, and are deleted.
STALE_TEMP_KEY_AGE = timedelta(hours=1)

# S3 error codes meaning "these credentials aren't recognized (yet)".
_KEY_NOT_READY_CODES = {"InvalidAccessKeyId", "SignatureDoesNotMatch", "AccessDenied", "Forbidden", "403", "401"}


class DigitalOceanError(ProviderError):
    def __init__(self, message, status=None):
        super().__init__(message)
        self.status = status


def _parse_time(text):
    try:
        return datetime.fromisoformat(text.replace("Z", "+00:00"))
    except (AttributeError, ValueError):
        return None


def _key_from_json(obj) -> AccessKey:
    return AccessKey(
        access_key=obj.get("access_key"),
        name=obj.get("name") or "",
        grants=[Grant(bucket=g.get("bucket") or "", permission=g.get("permission") or "") for g in obj.get("grants") or []],
        created=obj.get("created_at") or "",
        secret_key=obj.get("secret_key"),
    )


class DigitalOceanProvider(S3BucketOps, StorageProvider):
    def __init__(self, provider_config):
        self._token = require_key(provider_config, "access-token", "digital-ocean")
        self._default_region = str(provider_config.get("region") or SPACES_REGIONS[0])
        self._session = requests.Session()
        self._session.headers.update({"Authorization": f"Bearer {self._token}", "Content-Type": "application/json"})
        self._temp_key = None
        self._s3_clients = {}

    @property
    def provider_name(self) -> str:
        return "DigitalOcean"

    # ---- DigitalOcean API ----

    def _api(self, method, path_or_url, **kwargs):
        url = path_or_url if path_or_url.startswith("http") else API_BASE + path_or_url
        if d.opt and d.opt.debug:
            debug(f"DigitalOcean API: {method} {url} {kwargs.get('params') or ''}")
        try:
            response = self._session.request(method, url, timeout=60, **kwargs)
        except requests.RequestException as e:
            raise ProviderError(f"could not reach the DigitalOcean API: {e}") from e
        if not response.ok:
            try:
                message = response.json().get("message") or response.text
            except ValueError:
                message = response.text
            raise DigitalOceanError(
                f"DigitalOcean API {method} {path_or_url} failed ({response.status_code}): {message}", status=response.status_code
            )
        if response.status_code == 204 or not response.content:
            return {}
        return response.json()

    def _create_key_raw(self, name, grants) -> AccessKey:
        result = self._api("POST", "/v2/spaces/keys", json={"name": name, "grants": grants})
        return _key_from_json(result["key"])

    def list_keys(self, bucket_name=None) -> list:
        params = {"per_page": 200}
        if bucket_name:
            params["bucket"] = bucket_name
        keys = []
        url = "/v2/spaces/keys"
        while url:
            result = self._api("GET", url, params=params)
            keys.extend(_key_from_json(k) for k in result.get("keys") or [])
            url = ((result.get("links") or {}).get("pages") or {}).get("next")
            # The "next" link already carries the query string.
            params = None
        if bucket_name:
            # Don't rely on the server-side filter alone: keep exactly the keys granted on this bucket.
            keys = [k for k in keys if bucket_name in k.buckets()]
        return keys

    def delete_key(self, access_key):
        deadline = time.monotonic() + KEY_DELETE_TIMEOUT
        while True:
            try:
                self._api("DELETE", f"/v2/spaces/keys/{access_key}")
                return
            except DigitalOceanError as e:
                if e.status != 404:
                    raise
                # DigitalOcean has answered this for a key it had just listed. Believe it only if the key is gone.
                if all(k.access_key != access_key for k in self.list_keys()):
                    return
                if time.monotonic() > deadline:
                    raise
            time.sleep(KEY_PROPAGATION_POLL_INTERVAL)

    def create_key(self, name, bucket: Bucket, permission) -> AccessKey:
        return self._create_key_raw(name, [{"bucket": bucket.name, "permission": permission}])

    # Spaces has no bucket tags, so ownership is recorded with a marker key that has no
    # grants. Such a key is refused every S3 request, and its secret is never kept.

    def mark_owned(self, bucket: Bucket):
        self._create_key_raw(OWNER_KEY_NAME_PREFIX + bucket.name, [])

    def unmark_owned(self, bucket_name):
        for key in self.list_keys():
            if key.is_owner_marker() and key.name == OWNER_KEY_NAME_PREFIX + bucket_name:
                self.delete_key(key.access_key)

    def owned_bucket_names(self) -> set:
        return {k.name[len(OWNER_KEY_NAME_PREFIX) :] for k in self.list_keys() if k.is_owner_marker()}

    def check_auth(self):
        self._api("GET", "/v2/spaces/keys", params={"per_page": 1})

    # ---- Temporary admin key for S3 calls ----

    def _delete_stale_temp_keys(self):
        cutoff = datetime.now(timezone.utc) - STALE_TEMP_KEY_AGE
        for key in self.list_keys():
            created = _parse_time(key.created)
            if key.is_temporary() and created and created < cutoff:
                if d.opt and d.opt.debug:
                    debug(f"Deleting stale temporary key {key.name} ({key.access_key})")
                try:
                    self.delete_key(key.access_key)
                except ProviderError as e:
                    debug(f"Warning: could not delete stale temporary key {key.access_key}: {e}")

    def _admin_key(self) -> AccessKey:
        if self._temp_key is None:
            self._delete_stale_temp_keys()
            name = TEMP_KEY_NAME_PREFIX + uuid.uuid4().hex[:8]
            self._temp_key = self._create_key_raw(name, [{"bucket": "", "permission": "fullaccess"}])
            if d.opt and d.opt.debug:
                debug(f"Created temporary key {name} ({self._temp_key.access_key})")
            self._wait_until_usable()
        return self._temp_key

    def _wait_until_usable(self):
        from botocore.exceptions import ClientError

        deadline = time.monotonic() + KEY_PROPAGATION_TIMEOUT
        quiet = d.opt and d.opt.quiet
        with Spinner("Waiting for DigitalOcean to activate a temporary access key", enabled=not quiet):
            while True:
                try:
                    self._s3(self._default_region).list_buckets()
                    return
                except ClientError as e:
                    code = str(e.response.get("Error", {}).get("Code"))
                    if code not in _KEY_NOT_READY_CODES or time.monotonic() > deadline:
                        raise
                    if d.opt and d.opt.debug:
                        debug(f"Temporary key not active yet ({code}), retrying")
                time.sleep(KEY_PROPAGATION_POLL_INTERVAL)

    def _s3(self, region):
        if region not in self._s3_clients:
            key = self._admin_key()
            self._s3_clients[region] = make_s3_client(self.endpoint_url(region), region, key.access_key, key.secret_key)
        return self._s3_clients[region]

    def close(self):
        if self._temp_key is not None:
            key, self._temp_key = self._temp_key, None
            self._s3_clients = {}
            try:
                self.delete_key(key.access_key)
                if d.opt and d.opt.debug:
                    debug(f"Deleted temporary key {key.name} ({key.access_key})")
            except ProviderError as e:
                debug(f"Warning: could not delete temporary key {key.name} ({key.access_key}): {e}")

    # ---- Buckets (S3 API) ----

    def list_regions(self) -> list:
        return list(SPACES_REGIONS)

    def endpoint_url(self, region) -> str:
        return f"https://{region}.digitaloceanspaces.com"

    def create_bucket(self, name, region) -> Bucket:
        from botocore.exceptions import ClientError

        try:
            self._s3(region).create_bucket(Bucket=name)
        except ClientError as e:
            code = e.response.get("Error", {}).get("Code")
            if code == "BucketAlreadyOwnedByYou":
                raise BucketExistsError(f'You already have a bucket named "{name}"') from e
            if code == "BucketAlreadyExists":
                raise BucketExistsError(
                    f'The bucket name "{name}" is already taken. Bucket names are shared by all DigitalOcean customers'
                    " in a region, so choose a more distinctive name."
                ) from e
            raise
        return Bucket(name=name, region=region)

    def _list_region_buckets(self, region) -> list:
        from botocore.exceptions import BotoCoreError, ClientError

        try:
            listed = self._s3(region).list_buckets().get("Buckets") or []
        except (BotoCoreError, ClientError) as e:
            if d.opt and d.opt.debug:
                debug(f"Could not list buckets in {region}: {e}")
            return []
        buckets = []
        for b in listed:
            created = b.get("CreationDate")
            buckets.append(Bucket(name=b["Name"], region=region, created=created.isoformat() if created else ""))
        return buckets

    def list_buckets(self) -> list:
        """Every bucket in the account. Each Spaces endpoint lists only the buckets in
        its own region, so every region is asked, in parallel."""
        from concurrent.futures import ThreadPoolExecutor

        # Set up the key and clients first: they are created lazily and that isn't thread-safe.
        for region in SPACES_REGIONS:
            self._s3(region)
        with ThreadPoolExecutor(max_workers=len(SPACES_REGIONS)) as pool:
            per_region = pool.map(self._list_region_buckets, SPACES_REGIONS)
        return sorted((b for buckets in per_region for b in buckets), key=lambda b: b.name)

    def first_bucket_notice(self) -> str:
        return (
            "Note: DigitalOcean bills Spaces as a monthly subscription, a flat fee that includes some storage and"
            " transfer. It starts with your first bucket. See https://www.digitalocean.com/pricing/spaces-object-storage"
        )

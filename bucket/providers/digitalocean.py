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
    BucketNotEmptyError,
    BucketUsage,
    CorsRule,
    Grant,
    ProviderError,
    StorageProvider,
)

API_BASE = "https://api.digitalocean.com"

# Regions where Spaces is offered.
SPACES_REGIONS = ["nyc3", "sfo2", "sfo3", "ams3", "fra1", "lon1", "sgp1", "syd1", "blr1", "tor1", "atl1"]

# How long to wait for a newly issued Spaces key to start working: there is a
# short delay between the API returning a key and the S3 endpoints accepting it.
KEY_PROPAGATION_TIMEOUT = 90
KEY_PROPAGATION_POLL_INTERVAL = 3

# Temporary keys older than this are assumed to be left over from a run that
# was killed before it could clean up, and are deleted.
STALE_TEMP_KEY_AGE = timedelta(hours=1)

# S3 error codes meaning "these credentials aren't recognized (yet)".
_KEY_NOT_READY_CODES = {"InvalidAccessKeyId", "SignatureDoesNotMatch", "AccessDenied", "Forbidden", "403", "401"}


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


class DigitalOceanProvider(StorageProvider):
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
            raise ProviderError(f"DigitalOcean API {method} {path_or_url} failed ({response.status_code}): {message}")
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
        self._api("DELETE", f"/v2/spaces/keys/{access_key}")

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
            import boto3
            from botocore.config import Config as BotoConfig

            key = self._admin_key()
            self._s3_clients[region] = boto3.session.Session().client(
                "s3",
                region_name=region,
                endpoint_url=self.endpoint_url(region),
                aws_access_key_id=key.access_key,
                aws_secret_access_key=key.secret_key,
                config=BotoConfig(
                    signature_version="s3v4",
                    # Newer botocore sends checksum headers by default, which not every
                    # S3-compatible service accepts. Only send them when an operation needs them.
                    request_checksum_calculation="when_required",
                    response_checksum_validation="when_required",
                    retries={"max_attempts": 3, "mode": "standard"},
                ),
            )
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

    def bucket_usage(self, bucket: Bucket) -> BucketUsage:
        paginator = self._s3(bucket.region).get_paginator("list_objects_v2")
        objects = 0
        size = 0
        for page in paginator.paginate(Bucket=bucket.name):
            for obj in page.get("Contents") or []:
                objects += 1
                size += obj.get("Size") or 0
        return BucketUsage(objects=objects, size_bytes=size)

    def get_cors(self, bucket: Bucket) -> list:
        from botocore.exceptions import ClientError

        try:
            result = self._s3(bucket.region).get_bucket_cors(Bucket=bucket.name)
        except ClientError as e:
            if e.response.get("Error", {}).get("Code") == "NoSuchCORSConfiguration":
                return []
            raise
        return [
            CorsRule(
                origins=r.get("AllowedOrigins") or [],
                methods=r.get("AllowedMethods") or [],
                headers=r.get("AllowedHeaders") or [],
                expose_headers=r.get("ExposeHeaders") or [],
                max_age=r.get("MaxAgeSeconds"),
            )
            for r in result.get("CORSRules") or []
        ]

    def set_cors(self, bucket: Bucket, rules: list):
        s3_rules = []
        for rule in rules:
            s3_rule = {"AllowedOrigins": list(rule.origins), "AllowedMethods": list(rule.methods)}
            if rule.headers:
                s3_rule["AllowedHeaders"] = list(rule.headers)
            if rule.expose_headers:
                s3_rule["ExposeHeaders"] = list(rule.expose_headers)
            if rule.max_age is not None:
                s3_rule["MaxAgeSeconds"] = rule.max_age
            s3_rules.append(s3_rule)
        self._s3(bucket.region).put_bucket_cors(Bucket=bucket.name, CORSConfiguration={"CORSRules": s3_rules})

    def delete_cors(self, bucket: Bucket):
        self._s3(bucket.region).delete_bucket_cors(Bucket=bucket.name)

    def _is_empty(self, bucket: Bucket) -> bool:
        result = self._s3(bucket.region).list_objects_v2(Bucket=bucket.name, MaxKeys=1)
        return not result.get("Contents")

    def _delete_contents(self, bucket: Bucket):
        from botocore.exceptions import ClientError

        s3 = self._s3(bucket.region)
        # Unfinished multipart uploads also keep a bucket from being deleted.
        for page in s3.get_paginator("list_multipart_uploads").paginate(Bucket=bucket.name):
            for upload in page.get("Uploads") or []:
                s3.abort_multipart_upload(Bucket=bucket.name, Key=upload["Key"], UploadId=upload["UploadId"])
        try:
            pages = s3.get_paginator("list_object_versions").paginate(Bucket=bucket.name)
            for page in pages:
                entries = (page.get("Versions") or []) + (page.get("DeleteMarkers") or [])
                batch = [{"Key": v["Key"], "VersionId": v["VersionId"]} for v in entries]
                if batch:
                    s3.delete_objects(Bucket=bucket.name, Delete={"Objects": batch, "Quiet": True})
        except ClientError as e:
            if e.response.get("Error", {}).get("Code") != "NotImplemented":
                raise
        # Delete any plain objects too, in case versions were not listed.
        for page in s3.get_paginator("list_objects_v2").paginate(Bucket=bucket.name):
            batch = [{"Key": obj["Key"]} for obj in page.get("Contents") or []]
            if batch:
                s3.delete_objects(Bucket=bucket.name, Delete={"Objects": batch, "Quiet": True})

    def delete_bucket(self, bucket: Bucket, delete_contents=False):
        if delete_contents:
            self._delete_contents(bucket)
        elif not self._is_empty(bucket):
            raise BucketNotEmptyError(f'Bucket "{bucket.name}" is not empty')
        self._s3(bucket.region).delete_bucket(Bucket=bucket.name)

    def first_bucket_notice(self) -> str:
        return (
            "Note: DigitalOcean bills Spaces as a monthly subscription, a flat fee that includes some storage and"
            " transfer. It starts with your first bucket. See https://www.digitalocean.com/pricing/spaces-object-storage"
        )

"""Bucket operations done over the S3 API, shared by providers whose S3 service behaves the same.

A provider using S3BucketOps implements `_s3(region)`, returning a boto3 S3 client with access to
every bucket in the account.
"""

import time

from bucket.di import d
from bucket.log import Spinner, debug, info
from bucket.provider import Bucket, BucketNotEmptyError, BucketUsage, CorsRule

KEY_PROPAGATION_POLL_INTERVAL = 2
# The errors a key can give before the provider's S3 service has learned of it.
_KEY_NOT_READY_CODES = {"InvalidAccessKeyId", "SignatureDoesNotMatch", "AccessDenied", "Unauthorized", "Forbidden", "401", "403"}


def make_s3_client(endpoint_url, region, access_key, secret_key):
    import boto3
    from botocore.config import Config as BotoConfig

    return boto3.session.Session().client(
        "s3",
        region_name=region,
        endpoint_url=endpoint_url,
        aws_access_key_id=access_key,
        aws_secret_access_key=secret_key,
        config=BotoConfig(
            signature_version="s3v4",
            # Newer botocore sends checksum headers by default, which not every
            # S3-compatible service accepts. Only send them when an operation needs them.
            request_checksum_calculation="when_required",
            response_checksum_validation="when_required",
            retries={"max_attempts": 3, "mode": "standard"},
        ),
    )


def wait_until_key_usable(s3, bucket_name, provider_name, timeout, successes=1):
    """Wait until a new key works, so the settings printed for it can be used straight away. s3 is a client
    using the key, which must work this many times running. Never raises: the key's secret can't be shown
    again, so it must reach the user whatever happens here."""
    from botocore.exceptions import BotoCoreError, ClientError

    deadline = time.monotonic() + timeout
    remaining = successes
    with Spinner(f"Waiting for {provider_name} to activate the access key", enabled=not (d.opt and d.opt.quiet)):
        while True:
            try:
                s3.list_objects_v2(Bucket=bucket_name, MaxKeys=1)
                remaining -= 1
                if remaining == 0:
                    return
            except ClientError as e:
                code = str(e.response.get("Error", {}).get("Code"))
                if code not in _KEY_NOT_READY_CODES:
                    info(f"Warning: could not check that the new access key works: {e}")
                    return
                if d.opt and d.opt.debug:
                    debug(f"New key not active yet ({code}), retrying")
                remaining = successes
            except BotoCoreError as e:
                info(f"Warning: could not check that the new access key works: {e}")
                return
            if time.monotonic() > deadline:
                info("Warning: the new access key isn't working yet. It should start working within a few minutes.")
                return
            # Checks after the first success only confirm it, so needn't be so far apart.
            time.sleep(KEY_PROPAGATION_POLL_INTERVAL if remaining == successes else 0.5)


class S3BucketOps:
    def _s3(self, region):
        raise NotImplementedError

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
            # Backblaze spells this NoSuchCorsConfiguration.
            if str(e.response.get("Error", {}).get("Code")).lower() == "nosuchcorsconfiguration":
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
            # R2 doesn't implement object versioning.
            if e.response.get("Error", {}).get("Code") != "NotImplemented":
                raise
        # Delete any plain objects too, in case versions were not listed.
        for page in s3.get_paginator("list_objects_v2").paginate(Bucket=bucket.name):
            batch = [{"Key": obj["Key"]} for obj in page.get("Contents") or []]
            if batch:
                s3.delete_objects(Bucket=bucket.name, Delete={"Objects": batch, "Quiet": True})

    def delete_bucket(self, bucket: Bucket, delete_contents=False):
        from botocore.exceptions import ClientError

        if delete_contents:
            self._delete_contents(bucket)
        elif not self._is_empty(bucket):
            raise BucketNotEmptyError(f'bucket "{bucket.name}" is not empty')
        try:
            self._s3(bucket.region).delete_bucket(Bucket=bucket.name)
        except ClientError as e:
            if delete_contents or e.response.get("Error", {}).get("Code") != "BucketNotEmpty":
                raise
            # Listing objects doesn't show everything that keeps a bucket from being deleted.
            raise BucketNotEmptyError(
                f'bucket "{bucket.name}" is not empty: it has no current files, but still holds old versions of deleted'
                " or replaced files, or unfinished uploads"
            ) from e

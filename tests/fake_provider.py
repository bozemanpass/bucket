"""An in-memory StorageProvider, so CLI behavior can be tested without a cloud account."""

import itertools

from bucket.provider import (
    AccessKey,
    Bucket,
    BucketExistsError,
    BucketNotEmptyError,
    BucketUsage,
    Grant,
    StorageProvider,
)


class FakeProvider(StorageProvider):
    def __init__(self, provider_config=None):
        self.buckets = {}
        self.objects = {}
        self.keys = {}
        self.owned = set()
        self.cors = {}
        self.closed = False
        self._ids = itertools.count(1)

    def list_regions(self):
        return ["nyc3", "ams3"]

    def endpoint_url(self, region):
        return f"https://{region}.example.test"

    def check_auth(self):
        pass

    def create_bucket(self, name, region):
        if name in self.buckets:
            raise BucketExistsError(f'You already have a bucket named "{name}"')
        self.buckets[name] = Bucket(name=name, region=region, created="2026-12-06T00:00:00+00:00")
        self.objects[name] = 0
        return self.buckets[name]

    def list_buckets(self):
        return list(self.buckets.values())

    def bucket_usage(self, bucket):
        return BucketUsage(objects=self.objects[bucket.name], size_bytes=self.objects[bucket.name] * 100)

    def delete_bucket(self, bucket, delete_contents=False):
        if self.objects[bucket.name] and not delete_contents:
            raise BucketNotEmptyError("not empty")
        del self.buckets[bucket.name]
        del self.objects[bucket.name]
        self.cors.pop(bucket.name, None)

    def get_cors(self, bucket):
        return list(self.cors.get(bucket.name, []))

    def set_cors(self, bucket, rules):
        self.cors[bucket.name] = list(rules)

    def delete_cors(self, bucket):
        self.cors.pop(bucket.name, None)

    def add_key(self, name, grants):
        n = next(self._ids)
        key = AccessKey(access_key=f"AK{n}", name=name, grants=[Grant(b, p) for b, p in grants], secret_key=f"SECRET{n}")
        self.keys[key.access_key] = key
        return key

    def create_key(self, name, bucket, permission):
        return self.add_key(name, [(bucket.name, permission)])

    def list_keys(self, bucket_name=None):
        keys = list(self.keys.values())
        if bucket_name:
            keys = [k for k in keys if bucket_name in k.buckets()]
        # Like a real provider, a listing never includes secrets.
        return [AccessKey(k.access_key, k.name, k.grants, k.created) for k in keys]

    def delete_key(self, access_key):
        del self.keys[access_key]

    def mark_owned(self, bucket):
        self.owned.add(bucket.name)

    def unmark_owned(self, bucket_name):
        self.owned.discard(bucket_name)

    def owned_bucket_names(self):
        return set(self.owned)

    def close(self):
        self.closed = True

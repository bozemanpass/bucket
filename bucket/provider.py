import re
from abc import ABC, abstractmethod
from dataclasses import dataclass, field

from bucket.constants import KEY_NAME_PREFIX, OWNER_KEY_NAME_PREFIX, TEMP_KEY_NAME_PREFIX

# Permissions a key issued for one bucket can have. Every provider maps these
# onto its own access model.
PERMISSION_READ = "read"
PERMISSION_READWRITE = "readwrite"
KEY_PERMISSIONS = (PERMISSION_READWRITE, PERMISSION_READ)

# HTTP methods a CORS rule can allow: the ones the S3 API accepts.
CORS_METHODS = ("GET", "PUT", "POST", "DELETE", "HEAD")


class ProviderError(Exception):
    """A request to the provider's API failed."""


class BucketExistsError(ProviderError):
    """The bucket name is already taken, by this account or someone else's."""


class BucketNotEmptyError(ProviderError):
    """The bucket still holds objects."""


@dataclass
class Bucket:
    name: str
    region: str
    created: str = ""


@dataclass
class Grant:
    bucket: str
    permission: str


@dataclass
class AccessKey:
    access_key: str
    name: str
    grants: list = field(default_factory=list)
    created: str = ""
    # Only present on a key just created: providers never return it again.
    secret_key: str = None

    def buckets(self) -> list:
        return [g.bucket for g in self.grants if g.bucket]

    def is_temporary(self) -> bool:
        return self.name.startswith(TEMP_KEY_NAME_PREFIX)

    def is_owner_marker(self) -> bool:
        return self.name.startswith(OWNER_KEY_NAME_PREFIX) and not self.grants

    def is_internal(self) -> bool:
        """Keys the tool uses for its own purposes, never handed to anyone."""
        return self.is_temporary() or self.is_owner_marker()

    def is_tool_key(self) -> bool:
        """Whether this tool issued the key for use with a bucket."""
        return self.name.startswith(KEY_NAME_PREFIX) and not self.is_internal()


@dataclass
class CorsRule:
    """One rule of a bucket's CORS configuration: which web pages (origins) may make which
    requests to the bucket from a browser."""

    origins: list
    methods: list
    headers: list = field(default_factory=list)
    expose_headers: list = field(default_factory=list)
    max_age: int = None


# The rule set by --cors-allow-all: any page may make any request with any headers. ETag is
# exposed because browser upload libraries need it to complete multipart uploads.
ALLOW_ALL_CORS_RULES = [CorsRule(origins=["*"], methods=list(CORS_METHODS), headers=["*"], expose_headers=["ETag"])]


@dataclass
class BucketUsage:
    objects: int
    size_bytes: int


# The rules common to S3-compatible providers that don't allow dots: 3 to 63
# lowercase letters, digits and hyphens, starting and ending with a letter or digit.
_bucket_name_pattern = re.compile(r"^[a-z0-9][a-z0-9-]{1,61}[a-z0-9]$")


class StorageProvider(ABC):
    @abstractmethod
    def list_regions(self) -> list:
        """The regions where this provider can create buckets."""

    @abstractmethod
    def endpoint_url(self, region) -> str:
        """The S3 endpoint applications use to reach buckets in the region."""

    @abstractmethod
    def check_auth(self):
        """Make a cheap authenticated call; raise ProviderError if the credentials don't work."""

    @abstractmethod
    def create_bucket(self, name, region) -> Bucket:
        pass

    @abstractmethod
    def list_buckets(self) -> list:
        pass

    @abstractmethod
    def bucket_usage(self, bucket: Bucket) -> BucketUsage:
        pass

    @abstractmethod
    def delete_bucket(self, bucket: Bucket, delete_contents=False):
        """Delete the bucket. Raises BucketNotEmptyError if it holds objects and delete_contents is False."""

    @abstractmethod
    def get_cors(self, bucket: Bucket) -> list:
        """The bucket's CORS rules, as CorsRule objects; an empty list if it has none."""

    @abstractmethod
    def set_cors(self, bucket: Bucket, rules: list):
        """Replace the bucket's CORS configuration with the given CorsRule objects."""

    @abstractmethod
    def delete_cors(self, bucket: Bucket):
        """Remove the bucket's CORS configuration, if it has one."""

    @abstractmethod
    def create_key(self, name, bucket: Bucket, permission) -> AccessKey:
        """Issue a key that can use only the given bucket. The returned key carries its secret."""

    @abstractmethod
    def list_keys(self, bucket_name=None) -> list:
        pass

    @abstractmethod
    def delete_key(self, access_key):
        pass

    @abstractmethod
    def mark_owned(self, bucket: Bucket):
        """Record, in the provider account, that this tool created the bucket."""

    @abstractmethod
    def unmark_owned(self, bucket_name):
        """Remove the record made by mark_owned, once the bucket is gone."""

    @abstractmethod
    def owned_bucket_names(self) -> set:
        """Names of the buckets recorded as created by this tool."""

    def get_bucket(self, name) -> Bucket:
        return next((b for b in self.list_buckets() if b.name == name), None)

    def validate_bucket_name(self, name) -> str:
        """An explanation of what's wrong with the name, or None if it's valid."""
        if not _bucket_name_pattern.match(name):
            return (
                "Bucket names must be 3 to 63 characters long, use only lowercase letters, digits and hyphens,"
                " and start and end with a letter or digit"
            )
        return None

    def validate_key_name(self, name) -> str:
        """An explanation of why the provider won't accept the access key name, or None if it's valid."""
        return None

    def validate_region(self, region) -> bool:
        return region in self.list_regions()

    def region_descriptions(self) -> dict:
        """Plain descriptions of region names that don't explain themselves, keyed by region."""
        return {}

    def signing_region(self, region) -> str:
        """The region name an application should give its S3 client for a bucket in this region."""
        return region

    def application_environment(self) -> dict:
        """Environment variables, besides the credentials, that applications using Amazon's SDKs need."""
        return {}

    def application_warning(self) -> str:
        """What a user should know about applications that may not work with this provider; None if nothing."""
        return None

    def saved_config(self) -> dict:
        """Settings the provider worked out for itself, such as an account ID, for init to write to the config file."""
        return {}

    def first_bucket_notice(self) -> str:
        """A message for a user about to create their first bucket, e.g. about billing; None for no message."""
        return None

    def close(self):
        """Release anything the provider set up for this run (e.g. temporary credentials)."""

    @property
    def provider_name(self) -> str:
        return self.__class__.__name__

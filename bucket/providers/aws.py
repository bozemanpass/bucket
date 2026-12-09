"""Amazon S3, on AWS.

An AWS access key belongs to an IAM user, so each key this provider issues gets a user of its
own, with a policy that allows the use of one bucket. The users are kept apart from the
account's others by their path, /bucket-cli/<bucket>/.

The key in the config file belongs to a user made by SETUP_SCRIPT. It can do anything in S3,
but in IAM it can only make users under /bucket-cli/ that have AmazonS3FullAccess as their
permissions boundary. Whatever such a user's policy says, it can't do anything outside S3, so
the key can't be used to gain control of the rest of the AWS account.
"""

from bucket.config import require_key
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
from bucket.providers.s3 import S3BucketOps, make_s3_client, wait_until_key_usable

# The regions every account can use. AWS has others, which an account must opt in to.
REGIONS = {
    "us-east-1": "US East (N. Virginia)",
    "us-east-2": "US East (Ohio)",
    "us-west-1": "US West (N. California)",
    "us-west-2": "US West (Oregon)",
    "ca-central-1": "Canada (Central)",
    "sa-east-1": "South America (Sao Paulo)",
    "eu-central-1": "Europe (Frankfurt)",
    "eu-west-1": "Europe (Ireland)",
    "eu-west-2": "Europe (London)",
    "eu-west-3": "Europe (Paris)",
    "eu-north-1": "Europe (Stockholm)",
    "ap-south-1": "Asia Pacific (Mumbai)",
    "ap-northeast-1": "Asia Pacific (Tokyo)",
    "ap-northeast-2": "Asia Pacific (Seoul)",
    "ap-northeast-3": "Asia Pacific (Osaka)",
    "ap-southeast-1": "Asia Pacific (Singapore)",
    "ap-southeast-2": "Asia Pacific (Sydney)",
}
# The one region that create_bucket must not name.
UNNAMED_REGION = "us-east-1"

# The IAM path of the users made to hold access keys, followed by the bucket's name.
USER_PATH = "/bucket-cli/"
USER_POLICY_NAME = "bucket-access"
MAX_USER_NAME_LENGTH = 64

# Every user made must have this as its permissions boundary: SETUP_SCRIPT's policy insists on it.
PERMISSIONS_BOUNDARY = "arn:aws:iam::aws:policy/AmazonS3FullAccess"

# The tag recording that this tool created a bucket.
OWNER_TAG = {"Key": "created-by", "Value": "bucket-cli"}

READ_OBJECT_ACTIONS = ["s3:GetObject"]
WRITE_OBJECT_ACTIONS = ["s3:PutObject", "s3:DeleteObject", "s3:AbortMultipartUpload", "s3:ListMultipartUploadParts"]

# How long to wait for a new key to start working: it takes about 10 seconds. AWS's servers don't all
# learn of it at once, so the key must work several times running to count as ready.
KEY_PROPAGATION_TIMEOUT = 90
KEY_PROPAGATION_SUCCESSES = 5

_RESERVED_PREFIXES = ("xn--", "sthree-", "amzn-s3-demo-")
_RESERVED_SUFFIXES = ("-s3alias", "--ol-s3", "--x-s3", "--table-s3", "-an")

# Run by the user in AWS CloudShell to make the key for the config file. It can be run again, to
# replace a lost key. Lines are kept short so that they can be copied from a terminal.
SETUP_SCRIPT = """\
(
set -e
export AWS_PAGER=""
policy='{
  "Version": "2012-10-17",
  "Statement": [
    {"Sid": "ManageBuckets", "Effect": "Allow",
     "Action": "s3:*", "Resource": "*"},
    {"Sid": "FindKeys", "Effect": "Allow",
     "Action": ["iam:ListUsers", "iam:ListAccessKeys",
                "iam:GetAccessKeyLastUsed"],
     "Resource": "*"},
    {"Sid": "IssueKeysThatCanOnlyUseS3", "Effect": "Allow",
     "Action": ["iam:CreateUser", "iam:PutUserPolicy"],
     "Resource": "arn:aws:iam::*:user/bucket-cli/*",
     "Condition": {"StringEquals": {"iam:PermissionsBoundary":
       "arn:aws:iam::aws:policy/AmazonS3FullAccess"}}},
    {"Sid": "ManageIssuedKeys", "Effect": "Allow",
     "Action": ["iam:GetUser", "iam:TagUser", "iam:GetUserPolicy",
                "iam:CreateAccessKey", "iam:DeleteAccessKey",
                "iam:DeleteUserPolicy", "iam:DeleteUser"],
     "Resource": "arn:aws:iam::*:user/bucket-cli/*"}
  ]
}'
name=bucket-admin
account=$(aws sts get-caller-identity --query Account --output text)
arn="arn:aws:iam::$account:policy/$name"
aws iam get-policy --policy-arn "$arn" > /dev/null 2>&1 ||
  aws iam create-policy --policy-name $name \\
    --policy-document "$policy" > /dev/null
aws iam get-user --user-name $name > /dev/null 2>&1 ||
  aws iam create-user --user-name $name > /dev/null
aws iam attach-user-policy --user-name $name --policy-arn "$arn"
key=$(aws iam create-access-key --user-name $name --output text \\
  --query 'AccessKey.[AccessKeyId,SecretAccessKey]')
set -- $key
echo
echo "Access key ID:     $1"
echo "Secret access key: $2"
)
"""


def _error_code(e) -> str:
    return str(e.response.get("Error", {}).get("Code"))


def _bucket_policy(bucket_name, permission) -> str:
    import json

    bucket_actions = ["s3:ListBucket", "s3:GetBucketLocation"]
    object_actions = list(READ_OBJECT_ACTIONS)
    if permission == PERMISSION_READWRITE:
        bucket_actions.append("s3:ListBucketMultipartUploads")
        object_actions += WRITE_OBJECT_ACTIONS
    arn = f"arn:aws:s3:::{bucket_name}"
    statements = [
        {"Effect": "Allow", "Action": bucket_actions, "Resource": arn},
        {"Effect": "Allow", "Action": object_actions, "Resource": f"{arn}/*"},
    ]
    return json.dumps({"Version": "2012-10-17", "Statement": statements})


def _permission_from_policy(policy, bucket_name) -> str:
    """The permission that _bucket_policy made this policy for, or "other" if someone has changed it since."""
    import json

    for permission in (PERMISSION_READWRITE, PERMISSION_READ):
        if policy == json.loads(_bucket_policy(bucket_name, permission)):
            return permission
    return "other"


class AwsProvider(S3BucketOps, StorageProvider):
    def __init__(self, provider_config):
        self._key_id = str(require_key(provider_config, "access-key-id", "aws"))
        self._key = str(require_key(provider_config, "secret-access-key", "aws"))
        self._clients = {}

    @property
    def provider_name(self) -> str:
        return "AWS"

    def _service(self, name):
        """A client for an AWS service other than S3."""
        if name not in self._clients:
            import boto3

            self._clients[name] = boto3.session.Session().client(
                name, region_name=UNNAMED_REGION, aws_access_key_id=self._key_id, aws_secret_access_key=self._key
            )
        return self._clients[name]

    @property
    def _iam(self):
        return self._service("iam")

    def _s3(self, region):
        if ("s3", region) not in self._clients:
            self._clients["s3", region] = make_s3_client(self.endpoint_url(region), region, self._key_id, self._key)
        return self._clients["s3", region]

    def check_auth(self):
        from botocore.exceptions import BotoCoreError, ClientError

        try:
            arn = self._service("sts").get_caller_identity()["Arn"]
            if arn.endswith(":root"):
                raise ProviderError(
                    "this is an access key for the AWS account's root user, which controls everything in the account."
                    " Delete it, and make a key with the setup script instead. See the README."
                )
            self._iam.list_users(PathPrefix=USER_PATH, MaxItems=1)
            self._s3(UNNAMED_REGION).list_buckets(MaxBuckets=1)
        except ClientError as e:
            if _error_code(e) in ("InvalidClientTokenId", "InvalidAccessKeyId"):
                raise ProviderError(
                    f"AWS doesn't recognize the access key ID. If the key is new, wait a minute and try again. ({e})"
                ) from e
            if _error_code(e) == "SignatureDoesNotMatch":
                raise ProviderError(f"the secret access key doesn't match the access key ID. ({e})") from e
            if _error_code(e) == "AccessDenied":
                raise ProviderError(
                    f"the access key lacks permissions bucket needs. Make one with the setup script (see the README). ({e})"
                ) from e
            raise ProviderError(str(e)) from e
        except BotoCoreError as e:
            raise ProviderError(f"could not reach AWS: {e}") from e

    # ---- Access keys ----

    def _grants(self, user) -> list:
        """What a user made by this provider can do; empty if it has no policy yet."""
        bucket_name = user["Path"].removeprefix(USER_PATH).strip("/")
        try:
            policy = self._iam.get_user_policy(UserName=user["UserName"], PolicyName=USER_POLICY_NAME)["PolicyDocument"]
        except self._iam.exceptions.NoSuchEntityException:
            return []
        return [Grant(bucket=bucket_name, permission=_permission_from_policy(policy, bucket_name))]

    def _user_keys(self, user) -> list:
        try:
            listed = self._iam.list_access_keys(UserName=user["UserName"])["AccessKeyMetadata"]
        except self._iam.exceptions.NoSuchEntityException:
            return []  # Deleted since the users were listed.
        if not listed:
            return []
        # The access of a user made elsewhere can come from many places, so isn't worked out.
        grants = self._grants(user) if user["Path"].startswith(USER_PATH) else [Grant(bucket="", permission="unknown")]
        return [
            AccessKey(access_key=k["AccessKeyId"], name=user["UserName"], grants=grants, created=k["CreateDate"].isoformat())
            for k in listed
        ]

    def list_keys(self, bucket_name=None) -> list:
        from concurrent.futures import ThreadPoolExecutor

        path = f"{USER_PATH}{bucket_name}/" if bucket_name else "/"
        pages = self._iam.get_paginator("list_users").paginate(PathPrefix=path)
        users = [u for page in pages for u in page["Users"]]
        with ThreadPoolExecutor(max_workers=8) as pool:
            return [k for keys in pool.map(self._user_keys, users) for k in keys]

    def _get_issued_user(self, name) -> dict:
        """The user with this name, or None if it isn't one made by this provider."""
        from botocore.exceptions import ClientError

        try:
            user = self._iam.get_user(UserName=name)["User"]
        except ClientError as e:
            # The setup script's policy doesn't allow looking up any other users.
            if _error_code(e) == "AccessDenied":
                return None
            raise
        return user if user["Path"].startswith(USER_PATH) else None

    def _check_can_add_key(self, name, bucket: Bucket, permission):
        """Check that an existing user is one a new key for the bucket can be added to: the user's
        policy covers all its keys, so it must be the policy the new key is meant to have."""
        user = self._get_issued_user(name)
        if user is None or user["Path"] != f"{USER_PATH}{bucket.name}/":
            raise ProviderError(f'the AWS account already has a user named "{name}" for something else. Use another --key-label.')
        grants = self._grants(user)
        if grants and grants != [Grant(bucket=bucket.name, permission=permission)]:
            raise ProviderError(
                f'there is already a key named "{name}" with {grants[0].permission} access, and on AWS keys with the same'
                " name must have the same access. Use another --key-label."
            )

    def create_key(self, name, bucket: Bucket, permission) -> AccessKey:
        is_new_user = True
        try:
            self._iam.create_user(Path=f"{USER_PATH}{bucket.name}/", UserName=name, PermissionsBoundary=PERMISSIONS_BOUNDARY)
        except self._iam.exceptions.EntityAlreadyExistsException:
            self._check_can_add_key(name, bucket, permission)
            is_new_user = False
        try:
            self._iam.put_user_policy(
                UserName=name, PolicyName=USER_POLICY_NAME, PolicyDocument=_bucket_policy(bucket.name, permission)
            )
            created = self._iam.create_access_key(UserName=name)["AccessKey"]
        except self._iam.exceptions.LimitExceededException as e:
            if is_new_user:
                self._delete_user(name)
            raise ProviderError(
                f'AWS allows two access keys with the same name, and there are already two named "{name}".'
                " Revoke one of them with 'bucket revoke-key', or use another --key-label."
            ) from e
        except Exception:
            if is_new_user:
                self._delete_user(name)
            raise
        key = AccessKey(
            access_key=created["AccessKeyId"],
            name=name,
            grants=[Grant(bucket=bucket.name, permission=permission)],
            created=created["CreateDate"].isoformat(),
            secret_key=created["SecretAccessKey"],
        )
        self._wait_until_usable(key, bucket)
        return key

    def _wait_until_usable(self, key: AccessKey, bucket: Bucket):
        wait_until_key_usable(
            make_s3_client(self.endpoint_url(bucket.region), bucket.region, key.access_key, key.secret_key),
            bucket.name,
            "AWS",
            timeout=KEY_PROPAGATION_TIMEOUT,
            successes=KEY_PROPAGATION_SUCCESSES,
        )

    def _delete_user(self, name):
        """Delete a user that has no access keys."""
        try:
            self._iam.delete_user_policy(UserName=name, PolicyName=USER_POLICY_NAME)
        except self._iam.exceptions.NoSuchEntityException:
            pass
        self._iam.delete_user(UserName=name)

    def delete_key(self, access_key):
        name = self._iam.get_access_key_last_used(AccessKeyId=access_key)["UserName"]
        if self._get_issued_user(name) is None:
            raise ProviderError(
                f"access key {access_key} belongs to the AWS user \"{name}\", which bucket didn't make and won't change."
                " Delete the key in the AWS console, under IAM."
            )
        listed = self._iam.list_access_keys(UserName=name)["AccessKeyMetadata"]
        self._iam.delete_access_key(UserName=name, AccessKeyId=access_key)
        # The user exists only to hold keys, so it goes with the last one.
        if all(k["AccessKeyId"] == access_key for k in listed):
            self._delete_user(name)

    def validate_key_name(self, name) -> str:
        if len(name) > MAX_USER_NAME_LENGTH:
            return (
                f'The access key\'s name, "{name}", would be {len(name)} characters long, and AWS allows'
                f" {MAX_USER_NAME_LENGTH}. Use a shorter bucket name or key label"
            )
        return None

    # Ownership is recorded in a tag on the bucket, which create_bucket sets and which goes
    # when the bucket does, so there is nothing more to do to mark or unmark one.

    def mark_owned(self, bucket: Bucket):
        pass

    def unmark_owned(self, bucket_name):
        pass

    def _is_owned(self, bucket: Bucket) -> bool:
        from botocore.exceptions import ClientError

        try:
            return OWNER_TAG in self._s3(bucket.region).get_bucket_tagging(Bucket=bucket.name)["TagSet"]
        except ClientError as e:
            # AccessDenied: a bucket's own policy can keep even the account's administrators out.
            if _error_code(e) in ("NoSuchTagSet", "NoSuchBucket", "AccessDenied"):
                return False
            raise

    def owned_bucket_names(self) -> set:
        from concurrent.futures import ThreadPoolExecutor

        buckets = self.list_buckets()
        # Set up the clients first: they are created lazily and that isn't thread-safe.
        for region in {b.region for b in buckets}:
            self._s3(region)
        with ThreadPoolExecutor(max_workers=8) as pool:
            return {b.name for b, owned in zip(buckets, pool.map(self._is_owned, buckets)) if owned}

    # ---- Buckets ----

    def list_regions(self) -> list:
        return list(REGIONS)

    def region_descriptions(self) -> dict:
        return dict(REGIONS)

    def endpoint_url(self, region) -> str:
        return f"https://s3.{region}.amazonaws.com"

    def validate_bucket_name(self, name) -> str:
        problem = super().validate_bucket_name(name)
        if problem:
            return problem
        for prefix in _RESERVED_PREFIXES:
            if name.startswith(prefix):
                return f'AWS bucket names can\'t start with "{prefix}"'
        for suffix in _RESERVED_SUFFIXES:
            if name.endswith(suffix):
                return f'AWS bucket names can\'t end with "{suffix}"'
        return None

    def create_bucket(self, name, region) -> Bucket:
        from botocore.exceptions import ClientError

        configuration = {"Tags": [OWNER_TAG]}
        if region != UNNAMED_REGION:
            configuration["LocationConstraint"] = region
        try:
            self._s3(region).create_bucket(Bucket=name, CreateBucketConfiguration=configuration)
        except ClientError as e:
            if _error_code(e) == "BucketAlreadyOwnedByYou":
                raise BucketExistsError(f'You already have a bucket named "{name}"') from e
            if _error_code(e) == "BucketAlreadyExists":
                raise BucketExistsError(
                    f'The bucket name "{name}" is already taken. Bucket names are shared by all AWS customers,'
                    " so choose a more distinctive name."
                ) from e
            raise
        return Bucket(name=name, region=region)

    def list_buckets(self) -> list:
        # S3 gives the buckets' regions only when asked for a certain number of buckets at a time.
        pages = self._s3(UNNAMED_REGION).get_paginator("list_buckets").paginate(PaginationConfig={"PageSize": 1000})
        buckets = [
            Bucket(name=b["Name"], region=b["BucketRegion"], created=b["CreationDate"].isoformat())
            for page in pages
            for b in page.get("Buckets") or []
        ]
        return sorted(buckets, key=lambda b: b.name)

    def first_bucket_notice(self) -> str:
        return (
            "Note: AWS bills S3 by use: storage, requests and downloads. Downloading data can cost several times more than"
            " storing it for a month. See https://aws.amazon.com/s3/pricing/\n"
            "If your account is on AWS's free plan, AWS will close it, and you will lose what is stored in it, when the plan"
            " ends (within six months). To keep it, upgrade to the paid plan in the Billing and Cost Management console."
        )

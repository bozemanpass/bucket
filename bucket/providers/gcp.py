"""Google Cloud Storage, on Google Cloud Platform (GCP).

Applications use Google's S3-compatible service with an HMAC key, which belongs to a service
account. Each key this provider issues gets a service account of its own, which is given access to
one bucket in that bucket's IAM policy. The account's display name is the key's name, and its
description says which bucket it is for.

Everything the provider does itself goes through Google's own (JSON) APIs, because HMAC keys can't
manage service accounts, and the S3-compatible service has a CORS format of its own.

The key in the config file belongs to a service account made by SETUP_SCRIPT. Its role covers
storage, and making and deleting service accounts. It can't change who has access to the project, or
make credentials for other Google services, so the key can't be used to gain control of the project.
"""

import secrets
import time
from pathlib import Path

import requests

from bucket.config import require_key
from bucket.di import d
from bucket.log import debug, fatal_error, info
from bucket.provider import (
    PERMISSION_READ,
    PERMISSION_READWRITE,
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
from bucket.providers.s3 import make_s3_client, wait_until_key_usable

# Google's single regions, leaving out me-central2 (Dammam), which needs Google's approval to use.
REGIONS = {
    "us-central1": "Iowa",
    "us-east1": "South Carolina",
    "us-east4": "Northern Virginia",
    "us-east5": "Columbus",
    "us-south1": "Dallas",
    "us-west1": "Oregon",
    "us-west2": "Los Angeles",
    "us-west3": "Salt Lake City",
    "us-west4": "Las Vegas",
    "northamerica-northeast1": "Montreal",
    "northamerica-northeast2": "Toronto",
    "northamerica-south1": "Queretaro",
    "southamerica-east1": "Sao Paulo",
    "southamerica-west1": "Santiago",
    "europe-central2": "Warsaw",
    "europe-north1": "Finland",
    "europe-north2": "Stockholm",
    "europe-southwest1": "Madrid",
    "europe-west1": "Belgium",
    "europe-west2": "London",
    "europe-west3": "Frankfurt",
    "europe-west4": "Netherlands",
    "europe-west6": "Zurich",
    "europe-west8": "Milan",
    "europe-west9": "Paris",
    "europe-west10": "Berlin",
    "europe-west12": "Turin",
    "asia-east1": "Taiwan",
    "asia-east2": "Hong Kong",
    "asia-northeast1": "Tokyo",
    "asia-northeast2": "Osaka",
    "asia-northeast3": "Seoul",
    "asia-south1": "Mumbai",
    "asia-south2": "Delhi",
    "asia-southeast1": "Singapore",
    "asia-southeast2": "Jakarta",
    "asia-southeast3": "Bangkok",
    "australia-southeast1": "Sydney",
    "australia-southeast2": "Melbourne",
    "me-central1": "Doha",
    "me-west1": "Tel Aviv",
    "africa-south1": "Johannesburg",
}

S3_ENDPOINT = "https://storage.googleapis.com"
STORAGE_API = "https://storage.googleapis.com/storage/v1"
IAM_API = "https://iam.googleapis.com/v1"
SCOPES = ["https://www.googleapis.com/auth/cloud-platform"]

# The label recording that this tool created a bucket.
OWNER_LABEL = {"created-by": "bucket-cli"}

# Service account IDs are limited to 30 characters, too few for a key's name, so they are random.
ACCOUNT_ID_PREFIX = "bucket-cli-"
ACCOUNT_DESCRIPTION_PREFIX = "Access key for bucket: "
# Google's limit on a service account's display name, which holds the key's name.
MAX_KEY_NAME_LENGTH = 100

# The roles that give a key its access. legacyBucketReader lets it look up the bucket itself, which
# many applications do to test their connection.
PERMISSION_ROLES = {
    PERMISSION_READWRITE: {"roles/storage.objectUser", "roles/storage.legacyBucketReader"},
    PERMISSION_READ: {"roles/storage.objectViewer", "roles/storage.legacyBucketReader"},
}

# How long to wait for Google's services to learn of a new service account, which takes a few seconds.
ACCOUNT_PROPAGATION_TIMEOUT = 60
ACCOUNT_PROPAGATION_POLL_INTERVAL = 2
# How long to go on looking for an account that seems to be missing. New ones come and go for up to 9 seconds.
ACCOUNT_LOOKUP_TIMEOUT = 15
ACCOUNT_LOOKUP_POLL_INTERVAL = 0.5
# Keys made this recently may belong to such an account. Generous, in case this computer's clock is wrong.
RECENT_KEY_SECONDS = 300
# A new key works on and off for about 7 seconds before it settles down, so it must work for about that long to count as ready.
KEY_PROPAGATION_TIMEOUT = 90
KEY_PROPAGATION_SUCCESSES = 12

DELETE_WORKERS = 16

# Run by the user in Google's Cloud Shell to make the key for the config file. It can be run again,
# to replace a lost key. Lines are kept short so that they can be copied from a terminal.
SETUP_SCRIPT = """\
(
set -e
project=$(gcloud config get-value project 2> /dev/null)
if [ -z "$project" ]; then
  echo "Choose a project at the top of the page first."
  exit 1
fi
echo "Setting up project $project"
gcloud services enable iam.googleapis.com \\
  storage.googleapis.com --project="$project"
b=storage.buckets
h=storage.hmacKeys
a=iam.serviceAccounts
p=$b.create,$b.delete,$b.get,$b.list,$b.update
p=$p,$b.getIamPolicy,$b.setIamPolicy
p=$p,storage.objects.list,storage.objects.delete
p=$p,$h.create,$h.delete,$h.get,$h.list,$h.update
p=$p,$a.create,$a.delete,$a.get,$a.list
action=create
gcloud iam roles describe bucketAdmin \\
  --project="$project" > /dev/null 2>&1 && action=update
gcloud iam roles $action bucketAdmin --quiet \\
  --project="$project" --title=bucket-admin \\
  --permissions=$p > /dev/null
email=bucket-admin@$project.iam.gserviceaccount.com
gcloud iam service-accounts describe $email \\
  --project="$project" > /dev/null 2>&1 ||
  gcloud iam service-accounts create bucket-admin \\
    --project="$project"
# Google can take a few seconds to notice a new account.
for try in 1 2 3 4 5 6 7 8; do
  gcloud projects add-iam-policy-binding "$project" \\
    --member=serviceAccount:$email --condition=None \\
    --role=projects/$project/roles/bucketAdmin \\
    > /dev/null 2>&1 && break
  if [ $try = 8 ]; then
    echo "Could not give $email its role."
    exit 1
  fi
  sleep 5
done
gcloud iam service-accounts keys create bucket-key.json \\
  --iam-account=$email --project="$project"
cloudshell download bucket-key.json
)
"""


class GcpError(ProviderError):
    def __init__(self, message, status=None):
        super().__init__(message)
        self.status = status


def load_key_file(path) -> dict:
    """Read a service account's key file, checking that it is one."""
    import json

    path = Path(path).expanduser()
    try:
        key = json.loads(path.read_text())
    except OSError as e:
        fatal_error(f"Error: could not read the GCP key file {path}: {e.strerror}")
    except ValueError:
        key = None
    if not isinstance(key, dict) or key.get("type") != "service_account":
        fatal_error(f"Error: {path} is not a GCP service account key file. Make one with the setup script (see the README).")
    return key


def _permission_from_policy(policy, email) -> str:
    """What a bucket's IAM policy lets a service account do: "other" if someone has changed it since the
    key was issued, or "none" if it has no access left."""
    member = f"serviceAccount:{email}"
    roles = {b["role"] for b in policy.get("bindings") or [] if member in (b.get("members") or [])}
    if not roles:
        return "none"
    return next((p for p, expected in PERMISSION_ROLES.items() if roles == expected), "other")


def _is_recent(hmac_key) -> bool:
    from datetime import datetime, timezone

    created = datetime.fromisoformat(hmac_key["timeCreated"].replace("Z", "+00:00"))
    return abs((datetime.now(timezone.utc) - created).total_seconds()) < RECENT_KEY_SECONDS


def _cors_rule_to_json(rule: CorsRule) -> dict:
    # Google has one list for both the headers that requests may send and those that pages may read.
    headers = list(rule.headers) + [h for h in rule.expose_headers if h not in rule.headers]
    obj = {"origin": list(rule.origins), "method": list(rule.methods)}
    if headers:
        obj["responseHeader"] = headers
    if rule.max_age is not None:
        obj["maxAgeSeconds"] = rule.max_age
    return obj


def _cors_rule_from_json(obj) -> CorsRule:
    headers = obj.get("responseHeader") or []
    # "*" covers every header a request can send, so anything listed with it is there for pages to read.
    allows_any = "*" in headers
    return CorsRule(
        origins=obj.get("origin") or [],
        methods=obj.get("method") or [],
        headers=["*"] if allows_any else headers,
        expose_headers=[h for h in headers if h != "*"] if allows_any else headers,
        max_age=obj.get("maxAgeSeconds"),
    )


class GcpProvider(StorageProvider):
    def __init__(self, provider_config):
        self._key_info = load_key_file(str(require_key(provider_config, "credentials-file", "gcp")))
        self._project = self._key_info.get("project_id")
        self._authorized_session = None

    @property
    def provider_name(self) -> str:
        return "GCP"

    # ---- Google's JSON APIs ----

    @property
    def _session(self):
        if self._authorized_session is None:
            try:
                from google.auth.transport.requests import AuthorizedSession
                from google.oauth2 import service_account
            except ImportError as e:
                # The single-file executable holds compiled code for one version of Python on one platform.
                raise ProviderError(
                    "this copy of bucket can't use GCP with your computer's version of Python."
                    f" Install bucket with uv instead: see Install in the README. ({e})"
                ) from e
            from requests.adapters import HTTPAdapter
            from urllib3.util import Retry

            try:
                credentials = service_account.Credentials.from_service_account_info(self._key_info, scopes=SCOPES)
            except ValueError as e:
                raise ProviderError(f"the GCP key file is damaged: {e}") from e
            session = AuthorizedSession(credentials)
            # Retries only the methods that are safe to repeat, which doesn't include POST.
            retry = Retry(total=4, backoff_factor=0.5, status_forcelist=(429, 500, 502, 503, 504), raise_on_status=False)
            session.mount("https://", HTTPAdapter(max_retries=retry, pool_maxsize=DELETE_WORKERS))
            self._authorized_session = session
        return self._authorized_session

    def _request(self, method, url, **kwargs) -> dict:
        session = self._session
        from google.auth.exceptions import GoogleAuthError, RefreshError, TransportError

        if d.opt and d.opt.debug:
            debug(f"GCP API: {method} {url}")
        try:
            response = session.request(method, url, timeout=60, **kwargs)
        except RefreshError as e:
            raise GcpError(
                f"unauthorized: Google didn't accept the key file. The key may have been deleted, or this computer's clock"
                f" may be wrong. ({e})",
                status=401,
            ) from e
        except (GoogleAuthError, TransportError, requests.RequestException) as e:
            raise ProviderError(f"could not reach the Google Cloud API: {e}") from e
        try:
            body = response.json()
        except ValueError:
            body = {}
        if not response.ok:
            error = body.get("error") if isinstance(body, dict) else None
            message = (error.get("message") if isinstance(error, dict) else None) or response.text[:300] or "no details given"
            raise GcpError(f"Google Cloud API request failed ({response.status_code}): {message}", status=response.status_code)
        return body

    def _pages(self, url, **params):
        while True:
            page = self._request("GET", url, params=params)
            yield page
            if not page.get("nextPageToken"):
                return
            params["pageToken"] = page["nextPageToken"]

    @property
    def _accounts_url(self) -> str:
        return f"{IAM_API}/projects/{self._project}/serviceAccounts"

    @property
    def _hmac_keys_url(self) -> str:
        return f"{STORAGE_API}/projects/{self._project}/hmacKeys"

    @staticmethod
    def _bucket_url(name) -> str:
        return f"{STORAGE_API}/b/{name}"

    def check_auth(self):
        try:
            self._request("GET", f"{STORAGE_API}/b", params={"project": self._project, "maxResults": 1})
            self._request("GET", self._hmac_keys_url, params={"maxResults": 1})
            self._request("GET", self._accounts_url, params={"pageSize": 1})
        except GcpError as e:
            if e.status == 403:
                raise ProviderError(
                    "the key lacks permissions bucket needs. If it is new, wait a minute and try again. Otherwise make one"
                    f" with the setup script (see the README). ({e})"
                ) from e
            raise

    # ---- Access keys ----

    def _issued_accounts(self) -> dict:
        """The service accounts made by this provider to hold keys, by email address."""
        return {
            a["email"]: a
            for page in self._pages(self._accounts_url, pageSize=100)
            for a in page.get("accounts") or []
            if self._is_issued_account(a["email"])
        }

    @staticmethod
    def _bucket_of(account) -> str:
        """The name of the bucket an issued account is for, or "" if someone has changed its description."""
        description = account.get("description") or ""
        return description.removeprefix(ACCOUNT_DESCRIPTION_PREFIX) if description.startswith(ACCOUNT_DESCRIPTION_PREFIX) else ""

    def _is_issued_account(self, email) -> bool:
        return email.startswith(ACCOUNT_ID_PREFIX) and email.endswith(f"@{self._project}.iam.gserviceaccount.com")

    def _get_policy(self, bucket_name) -> dict:
        """A bucket's IAM policy; an empty one if the bucket is gone, or keeps even its administrators out."""
        try:
            return self._request("GET", f"{self._bucket_url(bucket_name)}/iam", params={"optionsRequestedPolicyVersion": 3})
        except GcpError as e:
            if e.status in (403, 404):
                return {}
            raise

    def _get_account(self, email) -> dict:
        """Look up one service account; None if it has been deleted."""
        try:
            return self._request("GET", f"{self._accounts_url}/{email}")
        except GcpError as e:
            if e.status == 404:
                return None
            raise

    def _find_account(self, email) -> dict:
        """Look up a service account that may be new; None if it stays missing for as long as a new one might."""
        deadline = time.monotonic() + ACCOUNT_LOOKUP_TIMEOUT
        while True:
            account = self._get_account(email)
            if account or time.monotonic() > deadline:
                return account
            time.sleep(ACCOUNT_LOOKUP_POLL_INTERVAL)

    # Google's servers take several seconds to agree about service accounts. Meanwhile both the list of accounts and
    # looking one up can miss a new account, or show a deleted one, and the answer can differ from one request to the
    # next. Bucket policies are always up to date. So an account is taken to be missing only if it stays missing, and
    # a key that has lost its access counts as revoked if either way of looking says that its account has gone.

    def _issued_key(self, hmac_key, listed_account, get_policy) -> AccessKey:
        """Describe a key issued by this provider; None if it has been revoked."""
        email = hmac_key["serviceAccountEmail"]
        # Only a new key is worth waiting for: an older one whose account is missing has been revoked.
        account = listed_account or (self._find_account(email) if _is_recent(hmac_key) else self._get_account(email))
        if account is None:
            return None
        bucket = self._bucket_of(account)
        permission = _permission_from_policy(get_policy(bucket), email) if bucket else "unknown"
        if permission == "none" and not (listed_account and self._get_account(email)):
            return None
        return self._key_from_json(hmac_key, account.get("displayName") or email, Grant(bucket=bucket, permission=permission))

    @staticmethod
    def _key_from_json(hmac_key, name, grant) -> AccessKey:
        return AccessKey(access_key=hmac_key["accessId"], name=name, grants=[grant], created=hmac_key.get("timeCreated") or "")

    def list_keys(self, bucket_name=None) -> list:
        from concurrent.futures import ThreadPoolExecutor

        accounts = self._issued_accounts()
        policies = {}

        def get_policy(name):
            if name not in policies:
                policies[name] = self._get_policy(name)
            return policies[name]

        def describe(hmac_key):
            email = hmac_key["serviceAccountEmail"]
            if self._is_issued_account(email):
                return self._issued_key(hmac_key, accounts.get(email), get_policy)
            # The access of an account made elsewhere can come from many places, so isn't worked out.
            return self._key_from_json(hmac_key, email, Grant(bucket="", permission="unknown"))

        hmac_keys = [k for page in self._pages(self._hmac_keys_url) for k in page.get("items") or []]
        with ThreadPoolExecutor(max_workers=8) as pool:
            keys = [k for k in pool.map(describe, hmac_keys) if k]
        return [k for k in keys if not bucket_name or bucket_name in k.buckets()]

    def _until_account_known(self, request):
        """Call request until Google's storage service has learned of the new service account it uses."""
        deadline = time.monotonic() + ACCOUNT_PROPAGATION_TIMEOUT
        while True:
            try:
                return request()
            except GcpError as e:
                unknown_account = e.status in (400, 404) and "service account" in str(e).lower()
                if not unknown_account or time.monotonic() > deadline:
                    raise
            time.sleep(ACCOUNT_PROPAGATION_POLL_INTERVAL)

    def _update_policy(self, bucket_name, change):
        """Apply change, a function that edits a list of bindings, to a bucket's IAM policy."""
        url = f"{self._bucket_url(bucket_name)}/iam"
        for attempts_left in (4, 3, 2, 1, 0):
            policy = self._request("GET", url, params={"optionsRequestedPolicyVersion": 3})
            change(policy.setdefault("bindings", []))
            try:
                # The policy includes an etag, so Google refuses it if someone else has changed it meanwhile.
                self._request("PUT", url, json=policy)
                return
            except GcpError as e:
                if e.status not in (409, 412) or not attempts_left:
                    raise
            time.sleep(1)

    def _grant_access(self, bucket_name, email, permission):
        def add(bindings):
            for role in sorted(PERMISSION_ROLES[permission]):
                bindings.append({"role": role, "members": [f"serviceAccount:{email}"]})

        self._update_policy(bucket_name, add)

    def _remove_access(self, bucket_name, email):
        def remove(bindings):
            for binding in bindings:
                binding["members"] = [m for m in binding.get("members") or [] if m != f"serviceAccount:{email}"]
            bindings[:] = [b for b in bindings if b["members"]]

        try:
            self._update_policy(bucket_name, remove)
        except GcpError as e:
            if e.status not in (403, 404):  # The bucket is gone, or isn't ours to change.
                raise

    def create_key(self, name, bucket: Bucket, permission) -> AccessKey:
        account = {"displayName": name, "description": ACCOUNT_DESCRIPTION_PREFIX + bucket.name}
        account_id = ACCOUNT_ID_PREFIX + secrets.token_hex(8)
        email = self._request("POST", self._accounts_url, json={"accountId": account_id, "serviceAccount": account})["email"]
        try:
            self._until_account_known(lambda: self._grant_access(bucket.name, email, permission))
            created = self._until_account_known(
                lambda: self._request("POST", self._hmac_keys_url, params={"serviceAccountEmail": email})
            )
        except Exception as e:
            try:
                self._remove_access(bucket.name, email)
                self._delete_account(email)
            except ProviderError as cleanup_error:
                info(f"Warning: could not delete the service account {email}, which can be deleted by hand: {cleanup_error}")
            if "constraint" in str(e).lower():
                raise ProviderError(
                    "your organization's policies don't allow access keys for service accounts, which bucket needs."
                    f" An organization administrator can change that: see the README. ({e})"
                ) from e
            raise
        key = AccessKey(
            access_key=created["metadata"]["accessId"],
            name=name,
            grants=[Grant(bucket=bucket.name, permission=permission)],
            created=created["metadata"].get("timeCreated") or "",
            secret_key=created["secret"],
        )
        self._wait_until_usable(key, bucket)
        return key

    def _wait_until_usable(self, key: AccessKey, bucket: Bucket):
        wait_until_key_usable(
            make_s3_client(S3_ENDPOINT, self.signing_region(bucket.region), key.access_key, key.secret_key),
            bucket.name,
            "Google",
            timeout=KEY_PROPAGATION_TIMEOUT,
            successes=KEY_PROPAGATION_SUCCESSES,
        )

    def _delete_account(self, email):
        self._until_account_known(lambda: self._request("DELETE", f"{self._accounts_url}/{email}"))

    def delete_key(self, access_key):
        url = f"{self._hmac_keys_url}/{access_key}"
        email = self._request("GET", url)["serviceAccountEmail"]
        account = self._find_account(email) if self._is_issued_account(email) else None
        if account:
            # The account exists only to hold the key. Deleting it deletes the key too, and stops it working
            # sooner than deleting only the key would. Bucket policies would go on listing the deleted account.
            if self._bucket_of(account):
                self._remove_access(self._bucket_of(account), email)
            self._delete_account(email)
            return
        try:
            self._request("PUT", url, json={"state": "INACTIVE"})  # Google won't delete an active key.
            self._request("DELETE", url)
        except GcpError:
            # Expected if the key went with its account, which Google can take a few seconds to show.
            if not self._is_issued_account(email) or self._is_key_active(url):
                raise

    def _is_key_active(self, url) -> bool:
        try:
            return self._request("GET", url).get("state") == "ACTIVE"
        except GcpError as e:
            if e.status == 404:
                return False
            raise

    def validate_key_name(self, name) -> str:
        if len(name) > MAX_KEY_NAME_LENGTH:
            return (
                f'The access key\'s name, "{name}", would be {len(name)} characters long, and GCP allows'
                f" {MAX_KEY_NAME_LENGTH}. Use a shorter bucket name or key label"
            )
        return None

    # Ownership is recorded in a label on the bucket, which create_bucket sets and which goes
    # when the bucket does, so there is nothing more to do to mark or unmark one.

    def mark_owned(self, bucket: Bucket):
        pass

    def unmark_owned(self, bucket_name):
        pass

    def owned_bucket_names(self) -> set:
        return {b["name"] for b in self._buckets_json() if OWNER_LABEL.items() <= (b.get("labels") or {}).items()}

    # ---- Buckets ----

    def list_regions(self) -> list:
        return list(REGIONS)

    def region_descriptions(self) -> dict:
        return dict(REGIONS)

    def endpoint_url(self, region) -> str:
        return S3_ENDPOINT

    def signing_region(self, region) -> str:
        return "auto"

    def application_environment(self) -> dict:
        # Google refuses uploads with the checksums that Amazon's SDKs have added by default since 2025.
        return {
            "AWS_REQUEST_CHECKSUM_CALCULATION": "when_required",
            "AWS_RESPONSE_CHECKSUM_VALIDATION": "when_required",
        }

    def application_warning(self) -> str:
        return (
            "Some applications can't use Google's S3 service: those written in Go with Amazon's SDK, unless they make"
            " allowance for Google.\n"
            'If yours reports "SignatureDoesNotMatch", look for a Google Cloud Storage setting in it (in rclone, set the'
            " provider to GCS)."
        )

    def validate_bucket_name(self, name) -> str:
        problem = super().validate_bucket_name(name)
        if problem:
            return problem
        if name.startswith("goog") or "google" in name:
            return 'GCP bucket names can\'t start with "goog" or contain "google"'
        return None

    def create_bucket(self, name, region) -> Bucket:
        settings = {
            "name": name,
            "location": region,
            "labels": OWNER_LABEL,
            # Otherwise Google keeps deleted files for a week, and bills for them.
            "softDeletePolicy": {"retentionDurationSeconds": 0},
            # Access is set for the bucket as a whole, never for single files, and never for the public.
            "iamConfiguration": {"uniformBucketLevelAccess": {"enabled": True}, "publicAccessPrevention": "enforced"},
        }
        try:
            self._request("POST", f"{STORAGE_API}/b", params={"project": self._project}, json=settings)
        except GcpError as e:
            if e.status == 409:
                raise BucketExistsError(
                    f'The bucket name "{name}" is already taken. Bucket names are shared by all Google Cloud customers,'
                    " so choose a more distinctive name."
                ) from e
            raise
        return Bucket(name=name, region=region)

    def _buckets_json(self) -> list:
        return [b for page in self._pages(f"{STORAGE_API}/b", project=self._project) for b in page.get("items") or []]

    def list_buckets(self) -> list:
        buckets = [
            Bucket(name=b["name"], region=b["location"].lower(), created=b.get("timeCreated") or "") for b in self._buckets_json()
        ]
        return sorted(buckets, key=lambda b: b.name)

    def _object_pages(self, bucket: Bucket, **params):
        for page in self._pages(f"{self._bucket_url(bucket.name)}/o", **params):
            yield page.get("items") or []

    def bucket_usage(self, bucket: Bucket) -> BucketUsage:
        objects = 0
        size = 0
        for page in self._object_pages(bucket, fields="items(size),nextPageToken"):
            objects += len(page)
            size += sum(int(o.get("size") or 0) for o in page)
        return BucketUsage(objects=objects, size_bytes=size)

    def _delete_object(self, bucket: Bucket, obj):
        from urllib.parse import quote

        url = f"{self._bucket_url(bucket.name)}/o/{quote(obj['name'], safe='')}"
        try:
            self._request("DELETE", url, params={"generation": obj["generation"]})
        except GcpError as e:
            if e.status != 404:  # Already gone, perhaps because a retried request had worked the first time.
                raise

    def _delete_contents(self, bucket: Bucket):
        from concurrent.futures import ThreadPoolExecutor

        with ThreadPoolExecutor(max_workers=DELETE_WORKERS) as pool:
            for page in self._object_pages(bucket, versions="true", fields="items(name,generation),nextPageToken"):
                for _ in pool.map(lambda o: self._delete_object(bucket, o), page):
                    pass

    def delete_bucket(self, bucket: Bucket, delete_contents=False):
        if delete_contents:
            self._delete_contents(bucket)
        elif next(self._object_pages(bucket, maxResults=1)):
            raise BucketNotEmptyError(f'bucket "{bucket.name}" is not empty')
        try:
            self._request("DELETE", self._bucket_url(bucket.name))
        except GcpError as e:
            if delete_contents or e.status != 409:
                raise
            raise BucketNotEmptyError(
                f'bucket "{bucket.name}" is not empty: it has no current files, but still holds old versions of deleted'
                " or replaced files"
            ) from e

    def get_cors(self, bucket: Bucket) -> list:
        result = self._request("GET", self._bucket_url(bucket.name), params={"fields": "cors"})
        return [_cors_rule_from_json(r) for r in result.get("cors") or []]

    def set_cors(self, bucket: Bucket, rules: list):
        self._request("PATCH", self._bucket_url(bucket.name), json={"cors": [_cors_rule_to_json(r) for r in rules]})

    def delete_cors(self, bucket: Bucket):
        self.set_cors(bucket, [])

    def first_bucket_notice(self) -> str:
        return (
            "Note: Google bills Cloud Storage by use: storage, requests and downloads. Downloading data can cost several"
            " times more than storing it for a month. See https://cloud.google.com/storage/pricing\n"
            "If your account is on Google Cloud's free trial, you will lose what is stored in it when the trial ends (after"
            " 90 days, or sooner if the credit runs out), unless you upgrade to a paid account first."
        )

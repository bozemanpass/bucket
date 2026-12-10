import json
import re

from bucket.constants import KEY_NAME_PREFIX
from bucket.di import d
from bucket.log import fatal_error, info, output
from bucket.provider import ALLOW_ALL_CORS_RULES, AccessKey, Bucket, CorsRule, StorageProvider

_label_pattern = re.compile(r"^[a-z0-9][a-z0-9-]{0,31}$")


def key_name(bucket_name: str, label: str) -> str:
    return f"{KEY_NAME_PREFIX}{bucket_name}-{label}"


def check_label(label: str):
    if not _label_pattern.match(label):
        fatal_error("Error: key labels must be 1 to 32 lowercase letters, digits and hyphens, starting with a letter or digit")


def check_key_name(provider: StorageProvider, name: str):
    problem = provider.validate_key_name(name)
    if problem:
        fatal_error(f"Error: {problem}")


def cors_rules_from_options(config, cors_name, allow_all) -> list:
    """The CORS rules chosen by a command's --cors <NAME> / --allow-all style options, or None for neither."""
    from bucket.config import get_cors_rules

    if cors_name and allow_all:
        fatal_error("Error: give either a CORS configuration name or the allow-all option, not both")
    if allow_all:
        return ALLOW_ALL_CORS_RULES
    if cors_name:
        return get_cors_rules(config, cors_name)
    return None


def cors_rule_to_json_obj(rule: CorsRule) -> dict:
    return {
        "origins": rule.origins,
        "methods": rule.methods,
        "headers": rule.headers,
        "expose_headers": rule.expose_headers,
        "max_age": rule.max_age,
    }


def format_cors_rule(rule: CorsRule) -> str:
    parts = [f"origins: {', '.join(rule.origins)}", f"methods: {', '.join(rule.methods)}"]
    if rule.headers:
        parts.append(f"headers: {', '.join(rule.headers)}")
    if rule.expose_headers:
        parts.append(f"expose-headers: {', '.join(rule.expose_headers)}")
    if rule.max_age is not None:
        parts.append(f"max-age: {rule.max_age}")
    return "; ".join(parts)


def find_bucket(provider: StorageProvider, name: str) -> Bucket:
    bucket = provider.get_bucket(name)
    if bucket is None:
        fatal_error(f'Error: no bucket named "{name}" found in your {provider.provider_name} account')
    return bucket


def confirm_destructive(description: str):
    output(f"Type YES (not y or yes or Yes) to confirm that you want to permanently {description}")
    if input() != "YES":
        fatal_error("Operation aborted, not confirmed by user")


def format_size(size_bytes: int) -> str:
    size = float(size_bytes)
    for unit in ("B", "KiB", "MiB", "GiB", "TiB"):
        if size < 1024 or unit == "TiB":
            return f"{int(size)} {unit}" if unit == "B" else f"{size:.1f} {unit}"
        size /= 1024


def bucket_to_json_obj(provider: StorageProvider, bucket: Bucket, managed=None) -> dict:
    obj = {
        "name": bucket.name,
        "region": bucket.region,
        "endpoint": provider.endpoint_url(bucket.region),
        "created": bucket.created,
    }
    if managed is not None:
        obj["managed"] = managed
    return obj


def key_to_json_obj(key: AccessKey) -> dict:
    return {
        "access_key": key.access_key,
        "name": key.name,
        "grants": [{"bucket": g.bucket, "permission": g.permission} for g in key.grants],
        "created": key.created,
    }


def key_permission(key: AccessKey, bucket_name: str) -> str:
    return next((g.permission for g in key.grants if g.bucket == bucket_name), "")


def print_credentials(provider: StorageProvider, bucket: Bucket, key: AccessKey, fmt: str):
    """Print everything an application needs to use the bucket, in the requested format."""
    endpoint = provider.endpoint_url(bucket.region)
    region = provider.signing_region(bucket.region)
    permission = key_permission(key, bucket.name)
    environment = provider.application_environment()
    warning = provider.application_warning()
    if fmt == "json":
        obj = {
            "endpoint": endpoint,
            "region": region,
            "bucket": bucket.name,
            "access_key": key.access_key,
            "secret_key": key.secret_key,
            "permission": permission,
            "key_name": key.name,
        }
        if environment:
            obj["environment"] = environment
        output(json.dumps(obj, indent=2))
    elif fmt == "env":
        output(f"AWS_ENDPOINT_URL={endpoint}")
        output(f"AWS_REGION={region}")
        output(f"AWS_ACCESS_KEY_ID={key.access_key}")
        output(f"AWS_SECRET_ACCESS_KEY={key.secret_key}")
        output(f"S3_BUCKET={bucket.name}")
        for variable, value in environment.items():
            output(f"{variable}={value}")
    else:
        output("Enter these settings in the application that will use the bucket:")
        output("")
        output(f"  Endpoint:    {endpoint}")
        output(f"  Region:      {region}")
        output(f"  Bucket:      {bucket.name}")
        output(f"  Access key:  {key.access_key}")
        output(f"  Secret key:  {key.secret_key}")
        output("")
        output(f"This key has {permission} access to this bucket only.")
        output("The secret key is shown only this once: copy it somewhere safe now.")
        output("If it is lost, make a new key with 'bucket create-key' and revoke this one with 'bucket revoke-key'.")
        if environment:
            output("")
            output("If uploads fail, set these environment variables for the application too:")
            for variable, value in environment.items():
                output(f"  {variable}={value}")
    if warning and not (d.opt and d.opt.quiet):
        if fmt == "text":
            info("")
        info(warning)

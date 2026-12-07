from pathlib import Path

default_config_dir_path = str(Path.home() / ".config" / "bucket")
default_config_file_path = default_config_dir_path + "/config.yml"

# Every access key this tool creates has a name starting with this prefix. That
# is how the tool recognizes its own keys, and through them its own buckets.
KEY_NAME_PREFIX = "bucket-cli-"
# Short-lived full-access keys the tool makes for its own S3 calls start with this.
TEMP_KEY_NAME_PREFIX = KEY_NAME_PREFIX + "tmp-"

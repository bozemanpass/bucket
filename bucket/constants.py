from pathlib import Path

default_config_dir_path = str(Path.home() / ".config" / "bucket")
default_config_file_path = default_config_dir_path + "/config.yml"

# Every access key this tool creates has a name starting with this prefix. That
# is how the tool recognizes its own keys.
KEY_NAME_PREFIX = "bucket-cli-"
# Short-lived full-access keys the tool makes for its own S3 calls start with this.
TEMP_KEY_NAME_PREFIX = KEY_NAME_PREFIX + "tmp-"
# On providers without bucket tags, the tool marks a bucket it created with a key
# named this prefix plus the bucket name, which has no permissions and whose secret
# is discarded. It exists only to record that the tool created the bucket.
OWNER_KEY_NAME_PREFIX = KEY_NAME_PREFIX + "owner-"

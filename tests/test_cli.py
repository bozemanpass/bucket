import json
import os
import stat

import pytest
from click.testing import CliRunner

from bucket import main as main_module
from bucket.main import main
from tests.fake_provider import FakeProvider


@pytest.fixture
def config_file(tmp_path):
    path = tmp_path / "config.yml"
    path.write_text("digital-ocean:\n    access-token: dop_v1_test\n    region: nyc3\n")
    return str(path)


@pytest.fixture
def provider(monkeypatch):
    fake = FakeProvider()
    monkeypatch.setattr(main_module, "create_provider", lambda name, cfg: fake)
    return fake


def run(config_file, *args, input=None):
    result = CliRunner(mix_stderr=False).invoke(main, ["--config-file", config_file, *args], input=input, catch_exceptions=False)
    return result


class TestCreate:
    def test_creates_bucket_and_scoped_key(self, config_file, provider):
        result = run(config_file, "create", "my-backups", "-o", "json")
        assert result.exit_code == 0, result.output
        creds = json.loads(result.stdout)
        assert creds["bucket"] == "my-backups"
        assert creds["region"] == "nyc3"
        assert creds["endpoint"] == "https://nyc3.example.test"
        assert creds["secret_key"]
        assert creds["permission"] == "readwrite"
        key = provider.keys[creds["access_key"]]
        assert key.buckets() == ["my-backups"]
        assert key.is_tool_key()
        assert provider.closed

    def test_env_output(self, config_file, provider):
        result = run(config_file, "create", "my-backups", "-o", "env")
        assert "AWS_ACCESS_KEY_ID=AK1" in result.stdout
        assert "S3_BUCKET=my-backups" in result.stdout

    @pytest.mark.parametrize("fmt", ["text", "json", "env"])
    def test_prints_what_applications_need_besides_credentials(self, config_file, provider, fmt):
        provider.application_environment = lambda: {"SOME_SETTING": "some_value"}
        provider.application_warning = lambda: "Some applications won't work"
        result = run(config_file, "create", "my-bucket", "-o", fmt)
        assert result.exit_code == 0, result.output
        if fmt == "json":
            assert json.loads(result.stdout)["environment"] == {"SOME_SETTING": "some_value"}
        else:
            assert "SOME_SETTING=some_value" in result.stdout
        assert "won't work" in result.stderr and "won't work" not in result.stdout

    def test_region_override_and_read_permission(self, config_file, provider):
        result = run(config_file, "create", "my-backups", "-r", "ams3", "--permission", "read", "-o", "json")
        creds = json.loads(result.stdout)
        assert creds["region"] == "ams3"
        assert creds["permission"] == "read"

    def test_invalid_name_rejected(self, config_file, provider):
        result = run(config_file, "create", "My_Bucket")
        assert result.exit_code == 1
        assert "invalid bucket name" in result.stderr
        assert not provider.buckets

    def test_unknown_region_rejected(self, config_file, provider):
        result = run(config_file, "create", "my-backups", "-r", "mars1")
        assert result.exit_code == 1
        assert not provider.buckets

    def test_existing_bucket_rejected(self, config_file, provider):
        provider.create_bucket("my-backups", "nyc3")
        result = run(config_file, "create", "my-backups")
        assert result.exit_code == 1
        assert "already have a bucket" in result.stderr

    def test_dry_run_creates_nothing(self, config_file, provider):
        result = run(config_file, "--dry-run", "create", "my-backups")
        assert result.exit_code == 0
        assert not provider.buckets and not provider.keys

    def test_unacceptable_key_name_creates_nothing(self, config_file, provider):
        provider.validate_key_name = lambda name: "too long"
        result = run(config_file, "create", "my-backups")
        assert result.exit_code == 1 and "too long" in result.stderr
        assert not provider.buckets
        assert run(config_file, "create", "my-backups", "--no-key").exit_code == 0

    def test_no_key(self, config_file, provider):
        result = run(config_file, "create", "my-backups", "--no-key")
        assert result.exit_code == 0
        assert "my-backups" in provider.buckets
        assert not provider.keys


CORS_CONFIG = """
cors:
    web-app:
        - origins: [https://app.example.com]
          methods: [GET, PUT]
          headers: "*"
          max-age: 600
        - origins: "*"
"""


@pytest.fixture
def cors_config_file(config_file):
    with open(config_file, "a") as f:
        f.write(CORS_CONFIG)
    return config_file


class TestCors:
    def test_create_with_named_cors(self, cors_config_file, provider):
        assert run(cors_config_file, "create", "site", "--cors", "web-app").exit_code == 0
        first, second = provider.cors["site"]
        assert first.origins == ["https://app.example.com"] and first.methods == ["GET", "PUT"] and first.max_age == 600
        assert second.origins == ["*"] and second.methods == ["GET", "HEAD"]

    def test_create_allow_all(self, config_file, provider):
        assert run(config_file, "create", "site", "--cors-allow-all").exit_code == 0
        (rule,) = provider.cors["site"]
        assert rule.origins == ["*"] and rule.headers == ["*"]
        assert set(rule.methods) == {"GET", "PUT", "POST", "DELETE", "HEAD"}

    def test_create_unknown_cors_name_creates_nothing(self, cors_config_file, provider):
        result = run(cors_config_file, "create", "site", "--cors", "nope")
        assert result.exit_code == 1
        assert "web-app" in result.stderr
        assert not provider.buckets and not provider.keys

    def test_create_rejects_both_cors_options(self, cors_config_file, provider):
        assert run(cors_config_file, "create", "site", "--cors", "web-app", "--cors-allow-all").exit_code == 1
        assert not provider.buckets

    def test_set_show_and_remove(self, cors_config_file, provider):
        run(cors_config_file, "create", "site")
        assert provider.cors == {}
        assert "CORS:      none" in run(cors_config_file, "info", "site").stdout

        assert run(cors_config_file, "set-cors", "site", "web-app").exit_code == 0
        text = run(cors_config_file, "info", "site").stdout
        assert "origins: https://app.example.com; methods: GET, PUT; headers: *; max-age: 600" in text
        obj = json.loads(run(cors_config_file, "info", "site", "-o", "json").stdout)
        assert obj["cors"][1] == {
            "origins": ["*"],
            "methods": ["GET", "HEAD"],
            "headers": [],
            "expose_headers": [],
            "max_age": None,
        }

        assert run(cors_config_file, "set-cors", "site", "--allow-all").exit_code == 0
        assert len(provider.cors["site"]) == 1

        assert run(cors_config_file, "remove-cors", "site").exit_code == 0
        assert json.loads(run(cors_config_file, "info", "site", "-o", "json").stdout)["cors"] == []

    def test_set_cors_needs_a_configuration(self, config_file, provider):
        run(config_file, "create", "site")
        result = run(config_file, "set-cors", "site")
        assert result.exit_code == 1
        assert "--allow-all" in result.stderr

    def test_foreign_bucket_needs_all(self, config_file, provider):
        provider.create_bucket("theirs", "nyc3")
        assert run(config_file, "set-cors", "theirs", "--allow-all").exit_code == 1
        assert run(config_file, "remove-cors", "theirs").exit_code == 1
        assert "theirs" not in provider.cors
        assert run(config_file, "set-cors", "--all", "theirs", "--allow-all").exit_code == 0
        assert "theirs" in provider.cors

    def test_dry_run_changes_nothing(self, config_file, provider):
        run(config_file, "create", "site")
        result = run(config_file, "--dry-run", "set-cors", "site", "--allow-all")
        assert result.exit_code == 0 and "origins: *" in result.stderr
        assert provider.cors == {}


class TestListAndInfo:
    def test_list_shows_only_tool_buckets_by_default(self, config_file, provider):
        run(config_file, "create", "mine")
        provider.create_bucket("theirs", "nyc3")
        assert run(config_file, "list", "-q").stdout.split() == ["mine"]
        assert sorted(run(config_file, "list", "-q", "--all").stdout.split()) == ["mine", "theirs"]

    def test_list_explains_hidden_buckets_when_empty(self, config_file, provider):
        provider.create_bucket("theirs", "nyc3")
        result = run(config_file, "list")
        assert result.exit_code == 0
        assert result.stdout == ""
        assert "1 other bucket(s)" in result.stderr and "--all" in result.stderr
        assert run(config_file, "--quiet", "list").stderr == ""

    def test_info_json(self, config_file, provider):
        run(config_file, "create", "mine")
        obj = json.loads(run(config_file, "info", "mine", "-o", "json").stdout)
        assert obj["name"] == "mine"
        assert obj["managed"] is True
        assert len(obj["keys"]) == 1

    def test_info_unknown_bucket(self, config_file, provider):
        assert run(config_file, "info", "nope").exit_code == 1


class TestDestroy:
    def test_destroy_revokes_bucket_only_keys(self, config_file, provider):
        run(config_file, "create", "mine")
        other = provider.add_key("someone-elses", [("mine", "read"), ("other", "read")])
        result = run(config_file, "destroy", "mine", input="YES\n")
        assert result.exit_code == 0, result.output
        assert "mine" not in provider.buckets
        assert list(provider.keys) == [other.access_key]

    def test_destroy_requires_exact_confirmation(self, config_file, provider):
        run(config_file, "create", "mine")
        result = run(config_file, "destroy", "mine", input="yes\n")
        assert result.exit_code == 1
        assert "mine" in provider.buckets

    def test_destroy_refuses_foreign_bucket(self, config_file, provider):
        provider.create_bucket("theirs", "nyc3")
        result = run(config_file, "destroy", "--no-confirm", "theirs")
        assert result.exit_code == 1
        assert "theirs" in provider.buckets
        assert run(config_file, "destroy", "--no-confirm", "--all", "theirs").exit_code == 0

    def test_destroy_non_empty_needs_force(self, config_file, provider):
        run(config_file, "create", "mine")
        provider.objects["mine"] = 3
        result = run(config_file, "destroy", "--no-confirm", "mine")
        assert result.exit_code == 1
        assert "--force" in result.stderr
        assert run(config_file, "destroy", "--no-confirm", "--force", "mine").exit_code == 0
        assert "mine" not in provider.buckets


class TestOwnership:
    def test_bucket_without_key_is_still_managed(self, config_file, provider):
        run(config_file, "create", "keyless", "--no-key")
        assert run(config_file, "list", "-q").stdout.split() == ["keyless"]
        assert run(config_file, "destroy", "--no-confirm", "keyless").exit_code == 0
        assert not provider.buckets

    def test_revoking_last_key_keeps_bucket_managed(self, config_file, provider):
        creds = json.loads(run(config_file, "create", "mine", "-o", "json").stdout)
        run(config_file, "revoke-key", "--no-confirm", creds["access_key"])
        assert run(config_file, "list", "-q").stdout.split() == ["mine"]

    def test_destroy_removes_ownership_record(self, config_file, provider):
        run(config_file, "create", "mine")
        run(config_file, "destroy", "--no-confirm", "mine")
        assert provider.owned == set()


class TestKeys:
    def test_create_list_revoke(self, config_file, provider):
        run(config_file, "create", "mine")
        creds = json.loads(
            run(config_file, "create-key", "mine", "--key-label", "reader", "--permission", "read", "-o", "json").stdout
        )
        assert creds["key_name"] == "bucket-cli-mine-reader"
        listed = run(config_file, "list-keys", "mine", "-q").stdout.split()
        assert creds["access_key"] in listed and len(listed) == 2
        assert run(config_file, "revoke-key", "--no-confirm", creds["access_key"]).exit_code == 0
        assert creds["access_key"] not in provider.keys

    def test_revoke_refuses_foreign_key(self, config_file, provider):
        key = provider.add_key("manual-key", [("x", "read")])
        assert run(config_file, "revoke-key", "--no-confirm", key.access_key).exit_code == 1
        assert key.access_key in provider.keys


class TestInit:
    def test_writes_private_config(self, tmp_path, monkeypatch):
        monkeypatch.setattr("bucket.subcommands.init.create_provider", lambda name, cfg: FakeProvider())
        path = tmp_path / "sub" / "config.yml"
        result = CliRunner(mix_stderr=False).invoke(
            main, ["--config-file", str(path), "init"], input="digital-ocean\ndop_v1_secret\nams3\n"
        )
        assert result.exit_code == 0, result.output
        text = path.read_text()
        assert "digital-ocean:" in text and "access-token: dop_v1_secret" in text and "ams3" in text
        assert stat.S_IMODE(os.stat(path).st_mode) == 0o600

    def test_saves_settings_the_provider_discovered(self, tmp_path, monkeypatch):
        class DiscoveringProvider(FakeProvider):
            def saved_config(self):
                return {"account-id": "acct123"}

        monkeypatch.setattr("bucket.subcommands.init.create_provider", lambda name, cfg: DiscoveringProvider())
        path = tmp_path / "config.yml"
        result = CliRunner(mix_stderr=False).invoke(
            main, ["--config-file", str(path), "init", "--provider", "cloudflare", "--region", "nyc3"], input="cfat_secret\n"
        )
        assert result.exit_code == 0, result.output
        text = path.read_text()
        assert "cloudflare:" in text and "api-token: cfat_secret" in text and "account-id: acct123" in text

    def test_backblaze_asks_for_both_parts_of_the_key_but_not_the_region(self, tmp_path, monkeypatch):
        class OneRegionProvider(FakeProvider):
            def list_regions(self):
                return ["us-west-004"]

        monkeypatch.setattr("bucket.subcommands.init.create_provider", lambda name, cfg: OneRegionProvider())
        path = tmp_path / "config.yml"
        result = CliRunner(mix_stderr=False).invoke(
            main, ["--config-file", str(path), "init", "--provider", "backblaze"], input="id123\nsecret456\n"
        )
        assert result.exit_code == 0, result.output
        assert path.read_text() == "backblaze:\n  key-id: id123\n  application-key: secret456\n  region: us-west-004\n"

    def test_aws_prints_the_setup_script_and_asks_for_both_parts_of_the_key(self, tmp_path, monkeypatch):
        monkeypatch.setattr("bucket.subcommands.init.create_provider", lambda name, cfg: FakeProvider())
        path = tmp_path / "config.yml"
        result = CliRunner(mix_stderr=False).invoke(
            main, ["--config-file", str(path), "init", "--provider", "aws", "--region", "nyc3"], input="AKIA1\nsecret456\n"
        )
        assert result.exit_code == 0, result.output
        assert "aws iam create-access-key" in result.stderr
        assert path.read_text() == "aws:\n  access-key-id: AKIA1\n  secret-access-key: secret456\n  region: nyc3\n"

    def test_gcp_prints_the_setup_script_and_keeps_a_private_copy_of_the_key_file(self, tmp_path, monkeypatch):
        monkeypatch.setattr("bucket.subcommands.init.create_provider", lambda name, cfg: FakeProvider())
        downloaded = tmp_path / "bucket-key.json"
        downloaded.write_text('{"type": "service_account", "project_id": "proj", "private_key_id": "0123456789abcdef"}')
        path = tmp_path / "config" / "config.yml"
        result = CliRunner(mix_stderr=False).invoke(
            main, ["--config-file", str(path), "init", "--provider", "gcp", "--region", "nyc3"], input=f"'{downloaded}'\n"
        )
        assert result.exit_code == 0, result.output
        assert "gcloud iam service-accounts keys create" in result.stderr
        copy = path.parent / "proj-0123456789ab.json"
        assert copy.read_text() == downloaded.read_text()
        assert stat.S_IMODE(os.stat(copy).st_mode) == 0o600
        assert path.read_text() == f"gcp:\n  credentials-file: {copy}\n  region: nyc3\n"

    def test_gcp_refuses_a_file_that_is_not_a_key(self, tmp_path):
        wrong = tmp_path / "wrong.json"
        wrong.write_text("{}")
        path = tmp_path / "config.yml"
        for options in (["--credentials-file", str(wrong)], ["--access-token", "x"], ["--credentials-file", str(tmp_path / "no")]):
            result = CliRunner(mix_stderr=False).invoke(main, ["--config-file", str(path), "init", "--provider", "gcp", *options])
            assert result.exit_code == 1 and result.stderr.startswith("Error:")
        assert not path.exists()

    def test_key_id_only_for_providers_that_use_one(self, tmp_path):
        path = tmp_path / "config.yml"
        result = CliRunner(mix_stderr=False).invoke(
            main, ["--config-file", str(path), "init", "--provider", "cloudflare", "--key-id", "x", "--access-token", "y"]
        )
        assert result.exit_code == 1 and "--key-id" in result.stderr
        assert not path.exists()

    def test_refuses_to_overwrite(self, config_file):
        result = CliRunner(mix_stderr=False).invoke(
            main, ["--config-file", config_file, "init", "--access-token", "x", "--region", "nyc3"]
        )
        assert result.exit_code == 1
        assert "already exists" in result.stderr


def test_version_needs_no_config(tmp_path):
    result = CliRunner(mix_stderr=False).invoke(main, ["--config-file", str(tmp_path / "missing.yml"), "version"])
    assert result.exit_code == 0


def test_unauthenticated_error_keeps_details():
    from bucket.main import _friendly_provider_error

    message = _friendly_provider_error(Exception("An error occurred (InvalidAccessKeyId) when calling the CreateBucket operation"))
    assert "unauthenticated" in message and "InvalidAccessKeyId" in message and "CreateBucket" in message


def test_access_denied_error_suggests_checking_permissions():
    from bucket.main import _friendly_provider_error

    message = _friendly_provider_error(Exception("An error occurred (AccessDenied) when calling the ListUsers operation"))
    assert "bucket check" in message and "ListUsers" in message

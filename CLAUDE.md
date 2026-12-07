# CLAUDE.md

## Project Overview

CLI tool (`bucket`) for creating and managing S3-compatible object storage buckets, and access keys scoped to them, on cloud providers (currently DigitalOcean Spaces). Sibling of `machine` (github.com/stirlingbridge/machine) and follows its house style. Built with Python and Click, packaged as a single-file executable via shiv.

- **Org**: Bozeman Pass (`github.com/bozemanpass/bucket`)
- **License**: AGPL-3.0-only
- **Python**: >=3.10

## Tech Stack

- **CLI framework**: Click 8.1.7
- **Provider APIs**: requests (DigitalOcean REST API, for Spaces keys), boto3 (S3 API, for buckets)
- **Config**: ruamel.yaml (reads `~/.config/bucket/config.yml`)
- **Build tooling**: uv (dependency management), hatchling (build backend), shiv (zipapp packaging)

## Project Structure

```
bucket/              # Main package
  main.py            # Click group entry point, friendly error wrapper
  config.py          # Config file loading and writing
  provider.py        # Abstract StorageProvider base class and data types
  util.py            # Key naming, credential output, shared helpers
  di.py              # Global CLI options
  providers/         # Provider implementations
    __init__.py      # Provider registry & factory
    digitalocean.py  # DigitalOcean Spaces provider
  subcommands/       # Click subcommands
tests/               # pytest; fake_provider.py is an in-memory provider for CLI tests
sh/                  # Shell scripts (build, lint, dev-setup)
```

## Conventions

- Keys the tool issues are named `bucket-cli-<bucket>-<label>`; temporary admin keys `bucket-cli-tmp-<hex>`. A bucket is "created by this tool" if it has a `bucket-cli-` key. Commands only act on those unless `--all`.
- Status messages go to stderr (`log.info`), results to stdout, so `-o json` output can be piped.
- Providers must clean up anything temporary in `close()`, which main registers with `call_on_close`.
- The user makes all git commits; don't commit.

## Development Commands

```bash
uv sync                    # Install dependencies (creates .venv)
uv run bucket --help       # Run CLI in development
uv run pytest tests/       # Tests
./sh/lint.sh --fix         # Auto-format with ruff, then lint
./sh/build-package.sh      # Build shiv executable to build/bucket
```

## Code Style

- **Linter & Formatter**: ruff (line length 132, max complexity 25, E203 ignored)

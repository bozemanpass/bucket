from dataclasses import dataclass


@dataclass
class CliOptions:
    debug: bool
    quiet: bool
    verbose: bool
    dry_run: bool


@dataclass
class Config:
    provider_name: str
    provider_config: dict
    region: str
    # The config file's 'cors' section: named CORS configurations, parsed on use by config.get_cors_rules.
    cors: dict = None


@dataclass
class MainCmdCtx:
    config: Config
    provider: object  # StorageProvider instance

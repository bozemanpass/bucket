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


@dataclass
class MainCmdCtx:
    config: Config
    provider: object  # StorageProvider instance

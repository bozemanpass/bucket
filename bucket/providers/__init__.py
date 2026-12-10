from bucket.log import fatal_error

KNOWN_PROVIDERS = ["digital-ocean", "cloudflare", "backblaze", "aws", "gcp"]


def create_provider(provider_name, provider_config):
    if provider_name == "digital-ocean":
        from bucket.providers.digitalocean import DigitalOceanProvider

        return DigitalOceanProvider(provider_config)
    elif provider_name == "cloudflare":
        from bucket.providers.cloudflare import CloudflareProvider

        return CloudflareProvider(provider_config)
    elif provider_name == "backblaze":
        from bucket.providers.backblaze import BackblazeProvider

        return BackblazeProvider(provider_config)
    elif provider_name == "aws":
        from bucket.providers.aws import AwsProvider

        return AwsProvider(provider_config)
    elif provider_name == "gcp":
        from bucket.providers.gcp import GcpProvider

        return GcpProvider(provider_config)
    else:
        fatal_error(f"Unknown provider: '{provider_name}'. Known providers: {', '.join(KNOWN_PROVIDERS)}")

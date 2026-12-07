from bucket.log import fatal_error

KNOWN_PROVIDERS = ["digital-ocean"]


def create_provider(provider_name, provider_config):
    if provider_name == "digital-ocean":
        from bucket.providers.digitalocean import DigitalOceanProvider

        return DigitalOceanProvider(provider_config)
    else:
        fatal_error(f"Unknown provider: '{provider_name}'. Known providers: {', '.join(KNOWN_PROVIDERS)}")

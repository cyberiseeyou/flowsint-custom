"""Maltego transform server registry (example/boilerplate).

Defines the TransformRegistry for the Maltego transform server.
The owner/author/host_url values here are the SDK defaults — update
them for your own deployment. The real transforms live in
sdk_transforms.py; this file only registers them with the server.
"""

from maltego_trx.decorator_registry import TransformRegistry

registry = TransformRegistry(
        owner="ACME Corporation",
        author="John Doe <johndoe@acme.com>",
        host_url="https://transforms.acme.com",
        seed_ids=["demo"]
)

# The rest of these attributes are optional

# metadata
registry.version = "0.1"

# global settings
# from maltego_trx.template_dir.settings import api_key_setting
# registry.global_settings = [api_key_setting]

# transform suffix to indicate datasource
# registry.display_name_suffix = " [ACME]"

# reference OAuth settings
# registry.oauth_settings_id = ['github-oauth']

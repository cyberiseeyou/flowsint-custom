"""Maltego transform server registry.

Defines the TransformRegistry for the Maltego transform server. The
real transforms live in sdk_transforms.py; this file only registers
them with the server. host_url comes from TPS_ROOT_URL (the loopback
HTTPS seed the transform server is served on).
"""

import os

from maltego_trx.decorator_registry import TransformRegistry

registry = TransformRegistry(
    owner="Wabash Valley IT",
    author="Mathew Conder <mathewconder3@gmail.com>",
    host_url=os.environ.get("TPS_ROOT_URL", "https://127.0.0.1:3000"),
    seed_ids=["conder"],
)

registry.version = "1.0"

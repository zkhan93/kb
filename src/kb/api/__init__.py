"""The inspector surface — read-only views onto the registry.

A thin adapter, per the architecture: it drives the registry and reports what
it finds. It holds no logic of its own, cannot mutate anything, and never
returns a secret.
"""

from kb.api.app import create_app

__all__ = ["create_app"]

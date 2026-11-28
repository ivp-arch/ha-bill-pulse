"""Provider registry."""

from __future__ import annotations

from .base import Provider
from .nen import NenProvider

PROVIDERS: dict[str, type[Provider]] = {NenProvider.KEY: NenProvider}

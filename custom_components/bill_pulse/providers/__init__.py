"""Provider registry."""

from __future__ import annotations

from .base import Provider
from .nen import NenProvider
from .octopus import OctopusProvider

PROVIDERS: dict[str, type[Provider]] = {
    NenProvider.KEY: NenProvider,
    OctopusProvider.KEY: OctopusProvider,
}

"""Provider registry."""

from __future__ import annotations

from .base import Provider
from .nen import NenProvider
from .octopus import OctopusProvider
from .plenitude import PlenitudeProvider

PROVIDERS: dict[str, type[Provider]] = {
    NenProvider.KEY: NenProvider,
    OctopusProvider.KEY: OctopusProvider,
    PlenitudeProvider.KEY: PlenitudeProvider,
}

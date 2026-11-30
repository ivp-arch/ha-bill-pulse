"""Provider registry."""

from __future__ import annotations

from .base import Provider
from .dimensione import DimensioneProvider
from .nen import NenProvider
from .octopus import OctopusProvider
from .plenitude import PlenitudeProvider

PROVIDERS: dict[str, type[Provider]] = {
    DimensioneProvider.KEY: DimensioneProvider,
    NenProvider.KEY: NenProvider,
    OctopusProvider.KEY: OctopusProvider,
    PlenitudeProvider.KEY: PlenitudeProvider,
}

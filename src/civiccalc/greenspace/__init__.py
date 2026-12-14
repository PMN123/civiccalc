# SPDX-License-Identifier: Apache-2.0
"""Geospatial calculations on the supplied source subset."""

from . import arbor, landcover, parcels, registry


def match(sources):
    return any(
        p.suffix.lower() in (".json", ".geojson", ".tif", ".tiff", ".gpkg", ".gml")
        for p in sources.values()
    )


def solve(question, context, sources):
    if any(p.suffix.lower() in (".tif", ".tiff") for p in sources.values()):
        result = landcover.solve(question, context or "", sources)
        if result:
            return result
    result = registry.solve(question, context or "", sources)
    if result:
        return result
    result = arbor.solve(question, context or "", sources)
    if result:
        return result
    return parcels.solve(question, context or "", sources)

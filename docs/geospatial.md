# Spatial calculators

Run `solve(question, context, sources)` with two strings and a mapping of source keys to local `pathlib.Path` objects. The returned value contains an answer and a list of evidence triples. Each triple identifies an input, a locator and a fact. A return value of `None` passes the request to another reader. Callers should validate the evidence and isolate parsing errors per request. Use UTF-8 source files and Python 3.12 with NumPy, Shapely 2.1 or newer, pyproj, Rasterio and defusedxml.

## Supported calculations

* **Building extracts** use nested address, external key and parcel links. Point proximity, projected footprint area, plot coverage, many-to-many join sizes and distinct counts use the identifier of the containing object. Arrays of records and wrapped arrays are supported.
* **Tree layers** use semantic field names and matching values to bind Latin and local names. The solver groups alternate encodings by ID, reads point features from GeoJSON or GeoPackage, and uses GML and XSD as corroborating evidence. It computes class shares, missing-value counts, record comparisons, planar distances, and intersections and unions of modeled circular crowns.
* **Tree registers** distinguish two point layers by their shared fields and the presence of a street attribute. Comparisons include exact and prefix-stripped key matches. Related 2D drawings support area, validity and union checks. Vertical extents come from the available Z values on a 3D part and can be compared against the full tree height.
* **Land-cover maps** use GeoTIFF legends and polygon boundaries. A grid cell enters a zone when its centre is inside. Invalid samples are excluded. Area weights use WGS84 ellipsoidal cell areas for longitude and latitude grids, or unit-converted projected cell area for metre-based grids. Cross-year transitions use a common valid mask on aligned grids. Independent edition totals can have different valid masks.

## Interpretation limits

These readers target known data layouts. The language recognizers are heuristic. They can miss qualifiers and can return a relevant calculation that answers only one part of a longer request. A returned candidate alone cannot establish correctness or coverage of every condition. Inspect field roles, inclusion rules, dates, coordinate units and denominators when evaluating new inputs.

The GeoJSON readers assume WGS84 unless another CRS is declared. The building reader expects WGS84 longitudes and latitudes. With no explicit projection for local distances it selects a local UTM zone. The park and street reader expects native projected coordinates in metres, diameters in metres and a documented girth unit. Crown discs are models. Their intersections do not measure true foliage. The tree-register reader infers links and source roles from the available attributes. Substantial renaming, partial files and ambiguous identifiers can break the mapping. Keep source files immutable during a run because caches use file paths, modification times and sizes.

Run `python -B -m unittest tests.test_spatial` from the project root for the synthetic checks. Fixtures include nested JSON, GeoJSON, read-only SQLite point records, WFS count XML, 3D coordinates, a pair of raster editions, a partly covered municipality and unsupported requests.

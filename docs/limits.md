# Using CivicCalc on another dataset

Start with a small subset you can check by hand. Change one input at a time and inspect the reported rows, properties or geometry before scaling up. Keep the metadata needed for units or reference systems with the data it describes.

## File handling

The library is intended for trusted local files. Reading untrusted PDFs, archives, workbooks or databases in a public upload service requires separate isolation and resource limits. The library uses in-process caches. Keep inputs immutable during a session and start a new process after replacing files.

## Interpretation

- Routing follows a fixed order. The first candidate wins. A file that fits two readers can therefore produce different results when a specific reader is requested.
- Language recognition uses English patterns, declared field names and observed types. Unexpected negation, arithmetic involving several quantities, and filters defined only in another document can be misinterpreted. The software cannot guarantee detection of every unsupported request.
- A citation may cover a group of rows or an entire field. The checks validate source identity and nonempty location text. They do not independently prove a numerical claim or that the location contains every operand.
- The [time-series reader](quantitative.md) uses timestamp labels and an inferred nominal interval. It cannot reconstruct physical elapsed time across every clock change. A reported zero can have several meanings.
- [Spatial operations](geospatial.md) depend on projection, units, boundary inclusion and source resolution. A projected footprint, an area label and the true area of a sloping surface are different measurements.
- The STEP reader supports a subset of geometry and placement types. It does not certify a model against a complete IFC schema. Room labels and property roles may be ambiguous. Verify inferred attributes against the model dictionary.
- The PDF reader targets printed frequency tables with a usable text layer. It does not perform OCR or reconstruct arbitrary page layouts.

For a new layout, add a small fictional fixture with a positive example, a changed value, a distractor column and an unsupported request. Include both the numerical expectation and the required evidence source in the test.

# CivicCalc

**Ask a question about municipal records. Get the calculation and the records behind it.**

A city meter logs 96 power readings in one day. The column adds up to 312. Can you put 312 kWh on the energy report?

In the [example data](src/civiccalc/example), the meter records average power in kW every 15 minutes. Each reading covers a quarter of an hour. The correct daily total is **78 kWh**. Ask about the same meter before noon and the answer drops to **36 kWh**.

CivicCalc runs locally in Python. It reads the files supplied for each question, applies a supported calculation and returns the source locations alongside its answer. It uses deterministic code and requires no model, credentials or hosted service.

## Try the meter example

Use Python 3.12 and a virtual environment. From the repository root, run the following.

```sh
python3.12 -m venv .venv
source .venv/bin/activate
python -m pip install .
civiccalc --demo
```

The demo prints the measurement period, mean and peak power, the source of the unit and the CSV row range. Change the time window or request structured output.

```sh
civiccalc 'How much energy did client 27 use before noon on 2032-04-05?' \
  src/civiccalc/example/readings.csv src/civiccalc/example/units.json --json
```

The same reader is available from Python.

```python
from pathlib import Path
from civiccalc import ask

folder = Path("src/civiccalc/example")
result = ask(
    "How many readings of client 27 were greater than 3 kW?",
    {"meter": folder / "readings.csv", "guide": folder / "units.json"},
)
print(result.status, result.text)  # 40 of 96 readings
for cite in result.evidence:
    print(cite.source, cite.location, cite.observation)
```

## What can it calculate?

| Input | Example operation | Code and fixtures |
| --- | --- | --- |
| GTFS schedules, service calendars and station graphs | Apply service exceptions, handle overnight trips and compare directed paths with stairs removed | [Reader](src/civiccalc/infrastructure/timetable.py) · [Tests](tests/test_timetable.py) |
| SQLite property graphs and building records | Count distinct links, measure roof area and distinguish projected area from surface area | [Reader](src/civiccalc/infrastructure/civic.py) · [Tests](tests/test_civic.py) |
| GeoJSON, GeoPackage and GeoTIFF | Reconcile registers, intersect modelled tree crowns, compute land-cover transitions on a common valid mask | [Methods](docs/geospatial.md) · [Tests](tests/test_spatial.py) |
| Meter data, counts and workbooks | Find a coincident peak, reconcile hourly and daily totals, compare designs and calculate period changes | [Methods](docs/quantitative.md) · [Tests](tests/test_quant.py) |
| IFC building models | Resolve space assignments, compose placements and project supported solids to a footprint | [Geometry](src/civiccalc/blueprint/step.py) · [Tests](tests/test_catalogues.py) |
| CSV with an XLSX variable catalogue | Match fields by name, filter rows, scale rates by area and compare groups | [Reader](src/civiccalc/dictionary.py) |
| PDF survey tables with a text layer | Check whether a rounded percentage is compatible with an integer count and a printed sample size | [Reader](src/civiccalc/survey.py) |

## How to read a result

The [dispatcher](src/civiccalc/engine.py) tries readers in order. A reader checks the file layout, binds the question to fields and operations, then returns text with source names, locations and observations. The dispatcher verifies citation structure and scope. Use `--reader` to choose a particular reader if several layouts are present.

- **candidate** means a reader returned an answer and passed structural checks. Review filters, time boundaries and units before relying on it.
- **partial** means a reader identified a missing part of the calculation. The dispatcher will prefer a complete candidate from another reader if one is available.
- **deferred** means no supported answer survived validation.

The language patterns are deliberately limited. A novel qualifier can be missed, and the first candidate can answer only part of a compound question. Citations allow review. They cannot guarantee the interpretation. Use trusted local inputs, keep them unchanged during a session and review the [limitations](docs/limits.md) before adapting this to a new data source.

## Reproduce the checks

From an activated virtual environment, run `./scripts/verify.sh` for installation, tests, the demo and the default benchmark. Run these commands separately to change the random seed or number of draws.

```sh
python -m unittest discover -s tests -t . -v
python -m benchmarks.run
python -m benchmarks.run --seed 4731 --draws 50
```

The default [regression panel](benchmarks/run.py) creates 24 fictional datasets. Each draw checks seven numerical results and three requests that should be declined. It varies meter numbers, time intervals, column order, dimensions, units and record values. The numerical checks compare the requested value against independently calculated values and check cited source names and nonempty locations.

The default run passed **240 of 240 checks** on Python 3.12. These checks reuse ten question patterns across three input families. They measure regression behavior on those patterns. They do not estimate accuracy on unfamiliar questions. The [unit tests](tests) exercise additional formats and failure cases.

## Origins and license

This project grew out of work on municipal question answering. The source-specific approach was informed by [Dëshmi's public design](https://github.com/Tharun2075/deshmi/tree/bc32354ea174e38219dc25da7f67985c8e2c1fd1). CivicCalc implements its own readers. All examples and test records here are invented.

[Apache 2.0](LICENSE) · [Acknowledgments](NOTICE)

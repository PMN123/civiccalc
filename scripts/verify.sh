#!/bin/sh
# Run from a Python 3.12 virtual environment.
set -eu
cd "$(dirname "$0")/.."
python -m pip install .
python -m unittest discover -s tests -t . -v
python -m civiccalc --demo
python -m benchmarks.run

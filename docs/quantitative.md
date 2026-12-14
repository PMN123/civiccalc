# Numerical source readers

These readers resolve operations against the sources assigned to one request. The calling code supplies a question, its context and a mapping of source identifiers to local paths. Each returned candidate carries locations and the facts or calculations at those locations. A reader may decline, and some results include a third element of `"partial"` to flag outstanding work.

## Supported operations

| Source pattern | Examples of what the program computes | Important assumptions |
| --- | --- | --- |
| Time labels with numbered meter columns | kW-to-kWh conversion, zero readings, reductions above a cap, simultaneous versus individual maxima, split tariffs and budget combinations | Power units must appear in accompanying metadata. Energy assumes the measurement applies throughout the nominal interval. Dates select timestamp labels. |
| Daily and hourly tables with matching counts | Daily reconciliation, missing time slots, grouped means, shares, rate calculations and recorded versus zero-filled denominators | The additional column holds hours 0 to 23. The reader checks the additive relationship of the count columns before using it. |
| Workbook with a delimited export and feature catalogue | Precision comparisons by input vector, counterfactual comparisons, response constraints, group extrema, weighting thresholds and a two-objective Pareto frontier | The workbook retains the original row addresses. Matching uses numeric inputs rounded to nine decimal places. Duplicated keys are excluded from precision comparisons. |
| Period workbooks with electricity or claims indicators | Peak power estimates, energy balances, growth, pooled loss, claims-to-account ratios, comparisons and period coverage | Split-year labels are aligned by both year suffixes. Same-sheet numeric arithmetic supports literals, cell references, parentheses and basic operators only. Unsupported formulas are unavailable. |

The readers use English expressions and data-type checks. They can miss a qualifier or select an unintended operation on compound requests. Citations identify the data used, but do not establish that the interpretation satisfies the entire request. These programs assume local, ordinary tabular records. Apply caller-level file bounds, time limits and output validation when using them with unfamiliar files.

## Verification

From the repository root, run the synthetic exercises.

```sh
python -B -m unittest tests.test_quant
```

The fixtures create their own CSV, JSON and XLSX files. Checks include altered readings, deliberately reordered exports, competing sources, missing units, unknown fields, irrelevant questions, omitted hours, conflicting hourly tables and unsupported formula expressions. Their results measure the tested operations only.

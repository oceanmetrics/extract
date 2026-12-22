# CLAUDE.md

Guidance for Claude Code in `oceanmetrics/extract`: the Python extraction engine of the Ocean Metrics platform. It
summarises a layer (ERDDAP grid, Zarr, COG, H3 Parquet, point records) by gazetteer places into metric values with
one weighting rule (see README.md "The rule"), on the Mac mini runner and with the same SQL in the browser.

**This repo is public from its first commit.** Never commit secrets, private emails or internal data: no Marine
Regions copies, no PPOW geometry. Fixtures are synthetic or from public sources.

## Commands

```sh
uv sync --group dev
uv run pytest -q                    # must be green before every commit
uv run pytest -q tests/test_package.py -k version
uv run om-extract --version
```

## Conventions

- 2-space indentation, snake_case, lowercase comments.
- One pytest per rule, with a small synthetic fixture asserting the exact output. A bug fix adds a named regression
  test. Pytest green before every commit.

## Schemas

`om_extract/schemas.py` resolves the platform JSON Schemas (`$OM_SCHEMAS_DIR`, else `node_modules/@oceanmetrics/catalog/schemas`,
else the sibling checkout `../platform/packages/catalog/schemas`) and validates documents against them; CI checks out
`oceanmetrics/platform` beside this repo for that. Never copy a schema into this repo.

## Structure first

Core logic lives in a documented, tested function in `om_extract/`. Notebooks and the CLI call it; they hold no logic
of their own, so a test can assert what they run.

## Copernicus Marine statistics

The gazetteer statistics of a Copernicus Marine dataset are read from Copernicus Marine's own STAC and ARCO Zarr store
(`readers/arco.py`, `engine_arco.py`, `om-extract run --cmems`), never through an ERDDAP: the ERDDAP path
(`engine.extract_chunked()`) is for ERDDAP grids. Both share the rule, the mask, the chunk store and the SQL; a change to
one of those is a change to both, and `tests/test_arco.py`'s parity test holds them together.

## The values contract

`om_extract/contract.py` is the one writer and validator of values files (`write_values()`, `validate_rows()` ...,
README.md "Contract"), moved from oceanmetrics/indicators, which imports it. Its schemas are the platform's `values-row`
and `values-provenance`; rules beyond JSON Schema live in `validate_rows()` / `validate_provenance()`, each with a test.

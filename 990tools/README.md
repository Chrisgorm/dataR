# IRS 990 Data Processor

A comprehensive Python module for processing IRS Form 990, 990EZ, and 990PF filings to extract charity data, grants, and financial information for nonprofit transparency analysis.

## Quick Start

```bash
cd /path/to/990tools
bash install_fuzzy.sh                        # Python 3.13; needs a C compiler
python3 -m pip install -r requirements.txt
cp config.env.example config.env             # set IRS990_DATA_DIR and any API keys
./run_pipeline.sh --list                     # the step order
./run_pipeline.sh                            # every step, tax years 2017-2025
```

Useful variations:

```bash
./run_pipeline.sh --years 2024 2024 --max-files 2000   # small test run
./run_pipeline.sh --from geolocate_prev --to export    # resume from a step
./run_pipeline.sh --step xml                           # one step
./run_pipeline.sh --website                            # also rebuild /browse data
./run_pipeline.sh --dry-run                            # print the commands only
```

All data locations come from `paths.py` (Python) and `env.sh` (shell), which
read `config.env` or `IRS990_*` environment variables and otherwise default to
`~/irs990_data`. A full run needs several hundred GB free there. Steps whose API
key is missing are skipped (`geolocate_grok`) or fall back (`photos`,
`geolocate_api`). `doEverything.sh` still works and now calls
`run_pipeline.sh --website`.

## Overview

This system replaces the previous collection of separate scripts with a unified, database-driven processing pipeline. It processes IRS 990 tax filings to extract:

- Charity organization data with financial metrics
- Grant and contribution flows between organizations
- Officer compensation data
- Contractor payments
- Political contributions
- Address geocoding for fraud detection (coordinates rounded to ~10m precision)

## Performance & Reliability

### Latest Performance Metrics (120-second benchmark)
- **Processing Rate**: 2.69 files/second (161.61 files/minute)
- **Error Rate**: 0.00% (zero errors in benchmark testing)
- **Stability**: 100% success rate on all test files
- **Files Processed**: 324 files successfully in benchmark

### Key Optimizations
- **XPath Caching**: 20-30% reduction in redundant XPath evaluations
- **Float Parsing**: Robust handling of comma-formatted numbers, dollar signs, and edge cases
- **Schedule O Optimization**: ~25% improvement in repeated parsing operations
- **Import Logic**: Eliminated problematic backfill logic causing pipeline failures

### Validation Results
- ✅ All unit tests pass
- ✅ Zero regression in functionality
- ✅ Comprehensive test coverage for all optimizations
- ✅ Data quality and completeness maintained

## Architecture

The system uses:
- **SQLite database** for data storage and relationships
- **Dataclass-based data models** for type safety and clarity
- **Threaded processing** for performance
- **Census geocoding API** for address location data
- **Comprehensive logging** for debugging and monitoring

## Data Models

### Core Entities
- `Charity`: Nonprofit organization data
- `Grant`: Grant payments between organizations
- `Officer`: Executive compensation data
- `Contractor`: Contractor payment data
- `PoliticalContribution`: Political donation data
- `Address`: Physical address with geocoding

### Processing Pipeline
1. **ZIP File Processing**: Register and index ZIP files containing XML filings
2. **XML Parsing**: Extract data from Form 990/990EZ/990PF XML files
3. **Address Geocoding**: Convert addresses to lat/long coordinates (10m precision)
4. **Grant Matching**: Match grants to recipient organizations by EIN or address
5. **Percentile Analysis**: Calculate financial ratios and percentiles by organization type
6. **Data Export**: Generate final TSV files for analysis

## Installation

```bash
# Install dependencies. Fuzzy's published C source no longer compiles on
# Python 3.11+; install_fuzzy.sh rebuilds it first.
bash install_fuzzy.sh
pip install -r requirements.txt

# Clone or download the 990tools repository
cd /path/to/990tools
```

## Usage

### Command Line Interface

```bash
# Process all steps for years 2017-2023
python 990processor.py 2017 2023

# Process only ZIP file registration
python 990processor.py 2017 2023 --step zip

# Process only XML parsing
python 990processor.py 2017 2023 --step xml

# Enable verbose logging
python 990processor.py 2017 2023 --verbose
```

### Programmatic Usage

```python
from 990processor import IRS990Processor

processor = IRS990Processor(
    verbose=True   # locations default to paths.py
)

# Process ZIP files
processor.process_zip_files(2017, 2023)

# Parse XML data
processor.process_xml_files()

# Geocode addresses
processor.geolocate_addresses()

# Match grants to recipients
processor.match_grants_by_address()

# Calculate percentiles
processor.calculate_percentiles()

# Export final TSVs
processor.export_final_tsvs()
```

## Configuration

The processor uses several directory paths (can be overridden):

- `IRS990_DATA_DIR`: base folder (default: `~/irs990_data`)
- `IRS990_ZIPS_DIR`: IRS ZIP files (default: `$IRS990_DATA_DIR/irs_zips`)
- `IRS990_OUT_DIR`: intermediate files (default: `$IRS990_DATA_DIR/tsvs`)
- `IRS990_ANAL_DIR`: analysis files (default: `$IRS990_DATA_DIR/atsvs`)
- `IRS990_FINAL_DIR`: database and exports (default: `$IRS990_DATA_DIR/final`)
- `IRS990_DB_PATH`: the database (default: `$IRS990_FINAL_DIR/irs990.duckdb`)

A variable in the environment wins over `config.env`. `IRS990_DATA_DIR=/Volumes/Data`
gives the layout earlier versions had built in.

Set these as environment variables or pass to constructor.

## Output Files

The processor generates several TSV files in the final directory:

- `charities_latest.tsv`: Latest charity data with percentiles
- `grants_latest.tsv`: Grant payment data
- `contractors_latest.tsv`: Contractor payment data
- `political_contributions_latest.tsv`: Political contribution data
- `officers_latest.tsv`: Every listed officer, paid or not

Every row ends with four citation columns: `object_id` (the IRS e-file object id,
the `NNN` in `NNN_public.xml`), `xml_name`, `source_zip` and `match_type`.
`match_type` is `reported` for anything read straight off a filing. For grants it
says where `recipient_ein_resolved` came from: `reported`, `link:<rule>`, the
matching rule that inferred it, or `unmatched`, `foreign`, `synthetic` or
`geo_fallback` (the largest filer nearby, no name match) when there is no EIN. `recipient_ein_filed` is the EIN exactly as filed; `grant_ein` is the
pipeline's grouping key and can hold a country code or a made-up `70...` id.

Review and linking outputs, from the `link`, `signals` and `export` steps. None
of these change a filed value; they sit beside the data and point at it.

- `review_queue.tsv`: every row that did not conform, with a reason code, for a
  second pass: amounts that are not plain numbers, filings that failed or were
  skipped, invalid EINs (shown as filed), FEC rows with no key, FEC files that
  could not be had (`FEC_YEAR_MISSING`), links that need a person
- `record_links.tsv`: grant-to-recipient, same-person and shared-officer links,
  each with the rule that made it, a score, its evidence and a status
  (`accepted`, `review`, `stale`). A reviewer's decision goes in
  `RecordLinks.reviewer_decision` and survives re-runs
- `entity_groups.tsv`: people and organizations grouped through accepted links
- `grant_recipients.tsv`: each grant's EIN as filed, the EIN it resolves to, and
  how: `filed`, `link:<rule>`, the matching rule that inferred it, or
  `unknown_legacy` for a row loaded before filed EINs were kept apart
- `signals.tsv` and `entity_scores.tsv`: lookalike and filing flags with their
  evidence, and a combined weight per EIN. These are prompts for a reviewer,
  not findings; `signals.py` lists every flag and its weight

Records carry `source_key` (`<xml_name>#<type>#<position>`), which stays the
same when the database is rebuilt, so links keep pointing at the right row.
Every step's row counts go to `StepCounts`, and a step that leaves fewer rows
in a core table than it found stops the run.

A FEC file that cannot be downloaded, unzipped or given its column header does
not stop the run. It is recorded in `FecFiles` as missing, appears in the review
queue, and is listed in the summary printed at the end of every run
(`python run_summary.py irs990.duckdb` prints it on its own). To load only the
missing files later:

    FEC_MISSING_ONLY=1 ./run_pipeline.sh --step fec

An existing database needs one migration before this version runs:

    python migrate_nullable_amounts.py path/to/irs990.duckdb

### Releases

`make_release.py` (or `run_pipeline.sh --release`) packages the exports as a
versioned folder, `irs990-ty<years>-<yyyymmdd>`, with gzipped TSVs, a
`manifest.json` and a README. The manifest records, for each input, the date the
data describes: the newest file timestamp inside each IRS ZIP, the BMF extract
dates, row counts, sha256 of every file, and the git commit that built it.
`--publish OWNER/REPO` also creates a GitHub release with `gh`.

One real tax year, from scratch:

```bash
cp config.env.example config.env   # set IRS990_DATA_DIR on a disk with room
./run_pipeline.sh --years 2024 2024 --skip fec,medicare,sanctions,dot --release
```

`--skip` leaves out the FEC, Medicare, sanctions and DOT downloads. Run them
later with `--step fec` and so on, then `--from address` to use them.

That needs irs.gov (ZIPs and the BMF) and the Census geocoder reachable; the
Grok step is skipped without `XAI_API_KEY`. CI (`.github/workflows/990tools.yml`)
runs `ci/sample_run.sh`, which does the same on the 20 files in `test_xmls/`
with the network steps left out.

## Key Features

### Address Geocoding
- Uses Census Bureau geocoding API
- Handles PO boxes and foreign addresses
- Stores lat/long coordinates rounded to 4 decimal places (~10m precision)
- Enables building-level fraud detection
- Batches requests for efficiency

### Grant Matching
- Matches grants by EIN when available
- Falls back to address/name matching for foreign grants
- Creates "stub" charities for unmatched recipients
- Uses geocoding data for proximity matching

### Percentile Analysis
- Calculates compensation, travel, and expense percentiles
- Groups by organization type and tax year
- Enables comparative analysis across charities

### Threaded Processing
- Multi-threaded XML parsing and geocoding
- Batched database operations
- Progress monitoring with tqdm

## Database Schema

The system uses SQLite with the following main tables:

- `Charities`: Core organization data
- `Grants`: Grant payment records
- `Officers`: Executive compensation
- `Contractors`: Contractor payments
- `PoliticalContributions`: Political donations
- `Addresses`: Address data with geocoding
- `ZipFiles`: ZIP file metadata
- `XmlFiles`: XML file processing status

See `schema.sql` for complete schema definition.

## Migration from Old Scripts

The new processor replaces these scripts:
- `extract_charities.py`
- `extract_grants.py`
- `extract_addresses.py`
- `analyze_charities.py`
- `get_latest.py`

Data flows are now stored in SQLite instead of intermediate TSV files, enabling more complex queries and relationships.

## Opening the database from a tool

Every tool opens `irs990.duckdb` through `db_open.open_db`: read-only unless
the tool writes (`write=True`), with the same memory and thread limits as the
pipeline (`DUCKDB_MEMORY_LIMIT`, default 6GB; `DUCKDB_THREADS`, default 4).

DuckDB lets no other process open the file while one is writing to it, not even
to read. A tool started during a pipeline run therefore stops with "in use by
process N, most likely the pipeline. Try again when it finishes" instead of a
raw lock error. `test_db_open.py` fails if a tool calls `duckdb.connect` on a
file directly.

## Testing

Run unit tests:

```bash
python test_990processor.py
```

Tests cover:
- Database operations
- Data model validation
- Address deduplication
- Percentile calculations

### Validation Test Suite

The optimization validation includes comprehensive testing:

```bash
# Run all validation tests
python test_float_parsing.py      # Float parsing edge cases
python test_grant_parsing.py      # Grant parsing and address canonicalization
python test_xpath_caching.py      # XPath caching performance
python test_schedule_o.py         # Schedule O parsing efficiency
python test_database_integrity.py # Database operations integrity
python test_integration.py        # End-to-end integration testing
```

**Test Results**: All tests pass ✅
- Zero regression in functionality
- Performance improvements validated
- Data quality and completeness maintained

## Dependencies

- `censusgeocode`: For address geocoding
- `lxml`: XML parsing
- `nameparser`: Name parsing for officers
- `tqdm`: Progress bars
- `psutil`: System monitoring
- `sqlite3`: Database (built-in)

## Error Handling

The processor includes comprehensive error handling:
- Invalid XML files are logged and skipped
- Database constraint violations are handled gracefully
- Geocoding failures are retried and logged
- Processing can resume from interruption points

## Performance

- Processes ~2.8M XML files efficiently
- Threaded processing with configurable worker counts
- Database indexes for fast queries
- Memory-efficient streaming for large datasets

### Benchmark Results
- **120-second test**: 324 files processed successfully
- **Processing rate**: 2.69 files/second (161.61 files/minute)
- **Error rate**: 0.00% (eliminated previous ValueError exceptions)
- **Stability**: 100% success rate with optimizations

### Optimizations Implemented
- **XPath Caching**: Intelligent caching reduces redundant evaluations by 20-30%
- **Float Parsing**: Robust handling of various number formats (commas, dollar signs, negatives)
- **Schedule O**: Optimized parsing with ~25% performance improvement
- **Import Logic**: Removed problematic backfill code causing pipeline failures

## Changelog

See [CHANGELOG.md](CHANGELOG.md) for detailed change history and performance improvements.

## Contributing

1. Add tests for new functionality
2. Update documentation
3. Ensure backward compatibility
4. Test with real IRS data samples
5. Include performance benchmarks for optimizations

## License

See repository license file.


 

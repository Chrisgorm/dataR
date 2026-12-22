# datawork

Point it at a dataset, answer the forks, get a report. `datawork` is the
990tools pipeline (download → parse → load into DuckDB → clean → match →
ratios and percentiles → export TSVs → visualize) generalized to any source,
with every decision the pipeline makes asked out loud and written down.

```bash
pip install -e datawork            # extras: [postgres] [mysql] [huggingface] [excel] [all]

datawork sources                    # the kinds of source it can connect to
datawork probe data/grants.csv      # size, columns, Big/Small suggestion; loads nothing
datawork init data/grants.csv       # guided run: asks each fork, saves workflow.yaml, runs
datawork run datawork_runs/grants/workflow.yaml   # replay; Big runs resume
```

`init --yes` takes every suggestion without asking. `--set key=value`
answers a fork up front (`--set scale.mode=big --set match.threshold=92`).
Big or Small is not asked: it is settled from the probe and recorded with
its reason, and `--set scale.mode=...` overrides it.
`run --set dotted.key=value` overrides one setting for one run, and the
override is recorded as a decision.

## Sources

| kind | URI | notes |
|---|---|---|
| file | `data.csv`, `exports/*.parquet`, `https://host/data.csv.gz` | CSV/TSV, Parquet, JSON/JSONL, Excel. DuckDB streams them, so size does not matter. Remote files are cached in the workdir. Unparseable CSV rows go to `rejected_rows.tsv` instead of failing the load. |
| sql | `sqlite:///app.db`, `duckdb:///x.duckdb`, `postgresql://me:${PGPASSWORD}@host/db`, any SQLAlchemy URL | `-O table=...` or `-O query=...`; with neither, it lists the tables and asks. Rows arrive in `chunk_rows` pieces through a server-side cursor. |
| api | `https://api.example.org/v1/items` | JSON REST. Finds the list of records and the pagination style (Link header, `next` URL, cursor) itself, or take `-O records_path=data.items -O 'pagination={style: page, page_param: page}'`. Every page is cached on disk, so a crashed run resumes where it stopped. Put tokens in `${ENV}` headers. |
| huggingface | `hf://datasets/owner/name` | `-O config=... -O split=...`. Uses the `datasets` library when installed (Big streams), otherwise the Hub's Parquet export. `HF_TOKEN` for gated sets. |
| notebook | `analysis.ipynb#df` | Runs the code cells and loads that DataFrame; with no `#name`, asks which. Asks before running code. |
| python | `py:package.module:function` | The function returns a DataFrame, a list of dicts, or an iterator of either (chunked). `-O 'kwargs={year: 2024}'`. |
| duckdb-sql | `sql:SELECT * FROM 'a.parquet' JOIN 'b.csv' USING (id)` | Anything DuckDB can already read, joined or filtered first. |

`${VAR}` anywhere in the URI or options is read from the environment when
the workflow runs, so secrets never land in `workflow.yaml`.

## The steps and the forks

Each step reads the tables the previous ones wrote in one DuckDB database.
Every fork has a suggestion, the evidence behind it, and who answered. They
all appear in the report's Decisions table and in `decisions.json`.

| step | fork | suggestion comes from |
|---|---|---|
| connect | which table / config / DataFrame; run this notebook's code? | what the source lists |
| scale | Big or Small (settled, not asked) | rows (2M line), size against RAM (a quarter), or unknown size (paged API, stream) → Big |
| scale | smoke run: cap the rows? | Big: 100,000 first; Small: everything |
| scale | memory before spilling to disk | half of RAM (Big) |
| ingest | (tolerant CSV parsing) | bad rows set aside, counted, exported |
| profile | — | every later suggestion is evidence from here |
| clean | cast text columns to numbers / dates / booleans | ≥98% of values parse; codes with leading zeros or ID-like names stay text |
| clean | drop columns | ≥95% empty, one value everywhere, or identical to another column |
| clean | treat placeholders (`N/A`, `-`, `null`) as empty | the placeholders actually found |
| clean | trim spaces; drop exact duplicate rows | found in the data |
| match | none / dedupe / reference | a name-like column with repeats |
| match | which column; exact / normalized / fuzzy | name-like header |
| match | does a shorter name inside a longer one count (token_set vs token_sort) | no: `Anthropic` is not `Anthropic Fellows Program` |
| match | fuzzy threshold | 90 |
| match | keep names a whole word apart separate (word guard) | yes: `... of Ohio` vs `... of Iowa` scores 91 |
| match | blocking columns | Big: a geography column, else first word of the name |
| aggregate | group by; measures; rank measure; trend column and grain | categories with 2–50 values; numeric non-ID columns; the date span |
| export | data file formats; Parquet partition column | TSV + Parquet; Big: first group-by column |
| designs | which output designs (below), and for each its columns | what the data can carry: a from/to pair, a state column, two years of dates |

### Big vs Small

|  | Small | Big |
|---|---|---|
| database | in memory, rebuilt each run | `work.duckdb` in the workdir, kept |
| profile | exact counts, distincts, quantiles | exact counts and nulls; HyperLogLog distincts; the rest from a 200,000-row reservoir sample |
| matching | every pair (blocked once past 5,000 distinct names) | always blocked |
| resume | — | a finished step is skipped unless its settings changed; a change redoes that step and everything after it |
| exports | TSV, Parquet | gzipped TSV, Parquet partitioned by a column |

3,000,000 rows (200 MB CSV) runs end to end in about 35 seconds on 4 cores;
a re-run with nothing changed takes under a second.

### Matching, in more detail

The cascade mirrors 990tools' EIN matching: exact text, then normalized
(case, punctuation, `&`, and legal suffixes `Inc/LLC/Corp/Ltd/...` removed),
then fuzzy (rapidfuzz). Every row says which rung matched it
(`match_method`) and the score. Pairs just under the threshold, and pairs
above it that the word guard stopped, go to `review_pairs.tsv` rather than
being merged or silently dropped. That queue is where a person, or later an
LLM, earns its cost.

- **dedupe** clusters spellings inside the dataset → `entity_id`,
  `entity_name` (the most common spelling), `entities.tsv`.
- **reference** looks each name up in another dataset, given as any source
  URI (a master list, the way the IRS BMF is for 990tools) → `ref_key`,
  `ref_name`, `unmatched.tsv`.

## Output designs

Each design follows a tool already on datarepublican.com and is a page that
opens from disk. `index.html` links the ones a run made.

| design | follows | drawn when | files |
|---|---|---|---|
| `sankey` | Charity explorer, Show Don't Tell | a from column and a to column (a payer and a payee, or a category and a name), sized by a measure | `sankey.html`; `sankey.json` in Show Don't Tell's schema, with an "Open in Show Don't Tell" link when it fits the builder's 24,000-character share URL |
| `network` | EA explorer, DSA explorer | a from column and a to column | `network.html` (Cytoscape, searchable, click for neighbors); `nodes.csv` and `edges.csv` in the EA explorer's columns |
| `map` | the early-vote and migration maps | a column of US states (codes or names) | `map.html`: one equal tile per state, shaded from zero |
| `trend` | the early-vote trackers ("against the same point in 2022 and 2024") | a date column covering two or more years | `trend.html`: running totals by day of year, a line per year, and each year read at the latest date |
| `table` | Principal officer search, Federal grant search | always | `table.html`: search, sort, download the filtered rows (first 50,000 rows) |
| `report` | — | always | `report.html` (below) |

The pages carry the site's look (fog ground, white panels, near-black chrome,
color only on data). Cytoscape is the site's own copy, inlined from
`assets/js/` when datawork runs inside this repo and loaded from the site
otherwise, so it is never vendored twice.

## Data files

In `<workdir>/out/`:

- `report.html`: the run report, one self-contained file. Decisions, pipeline timings,
  quality flags, per-column profile with histograms, totals, breakdown
  charts, the trend, matching results and the review queue, the cleaning SQL.
- `enriched.tsv` / `.parquet`: every cleaned row, plus `entity_id` or
  `ref_key`, ratios, and `<measure>_pctile` (percentile within its group).
- `by_<column>.tsv`, `by_entity.tsv`, `trend.tsv`: the summaries.
- `entities.tsv`, `review_pairs.tsv`, `unmatched.tsv`, `rejected_rows.tsv`,
  `profile.json`, `decisions.json`.

`workflow.yaml` (in the workdir) replays the run exactly.

## Not yet

- LLM steps (off by default by design): adjudicating `review_pairs`,
  naming columns, proposing cleaning rules. The review queue is the hook;
  a dry-run cost estimate should come with it, as 990tools' paid geocoding
  steps lack one.
- Geocoding and enrichment steps (990tools' geolocate trilogy).
- A browser UI over the same engine.
- County-level maps (the early-vote maps are counties): needs county geometry
  and a FIPS column.

## Traps

- **Relative paths resolve against where the workflow was made.** `init`
  records `source.base_dir`; file and database paths are joined to it, and
  `sql:` sources get it as DuckDB's `file_search_path`, so a replay from
  another directory reads the same files.
- **Fetch every result.** DuckDB 2 keeps a result open until it has been
  fetched to the end and refuses other work on the connection until then, so
  `fetchone()` on a query leaves the connection unusable. This code uses
  `fetchall()` throughout.
- **DuckDB cannot keep a CSV rejects table while unioning several files by
  name**, so tolerant parsing with `rejected_rows.tsv` applies to single files.
- **A matching block on a category splits entities.** Blocking on `program`
  makes one organization a separate entity per program. The wizard only
  suggests geographic columns.

## Tests

```bash
pip install -e 'datawork[dev]' && pytest datawork/tests -q
```

The API is tested against a local paged server, Hugging Face against a fake
Hub, so the suite needs no network.

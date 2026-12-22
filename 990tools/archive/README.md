# archive

Modules nothing in the pipeline imports, runs or references (checked against
every `.py`, `.sh`, `.yml` and `.sql` file in the repo). Kept so history and
one-off analysis stay easy to find; move a file back if it is needed again.

| File | What it was |
|---|---|
| `analyze_name_patterns.py` | one-off analysis of filer name patterns |
| `analyze_profile.py` | prints a `profile_output.prof` report |
| `generate_foreign_update.py` | generated `foreign_ein_update.sql` once |
| `geolocate1_processor.py` | replaced by `geolocate_prev_processor.py` |
| `name_rules_check.py` | one-off check of `name_rules.json.gz` |
| `parse_contractors.py` | replaced by contractor parsing in `base_parser.py` |
| `processing_strategy.py` | unused strategy classes from an earlier refactor |
| `tsv_exporter.py` | replaced by `export_processor.py` |
| `wordcounter.py` | word counts over `filer_name` in a TSV |

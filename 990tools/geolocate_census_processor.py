#!/usr/bin/env python3
"""geolocate_census_processor.py - Step geolocate_census: free Census bulk pass.

Reconstructed: irs990processor.py imported this module but it was never
committed. The work itself already lives in geocoding_api_processor.py
(process_census_pending_records, export_census_failures_for_patterns); this is
the step entry that irs990processor.run_geolocate_census() expects.

  geolocate_prev -> geolocate_census -> geolocate_api -> geolocate_grok -> geolocate_archive

Input:  Geocoding rows with status NULL / 'pending' / 'owners'.
Output: matches are written live; Census misses move to 'pending_api' for the
        next step. Once nothing is left pending, those misses are exported to
        {final_dir}/pending_api_failures_for_patterns.tsv.gz for pattern mining.
"""

from __future__ import annotations

from typing import Optional

from database_operations import DatabaseOperations
from geocoding_api_processor import GeocodingAPIProcessor
from logging_utils import log_info, log_warning


class GeolocateCensusProcessor:
    def __init__(self, db_ops: DatabaseOperations):
        self.db_ops = db_ops
        self.geocoder = GeocodingAPIProcessor(db_ops)

    def run(self, max_files: Optional[int] = None) -> int:
        log_info("=== Starting geolocate_census (Census bulk geocoder) ===")
        processed = self.geocoder.process_census_pending_records(max_files=max_files)

        # overnight_census_chunked_run.sh calls this step repeatedly with
        # --max-files; only export once the queue is fully drained.
        remaining = self.geocoder.get_total_work()
        if remaining == 0:
            try:
                self.geocoder.export_census_failures_for_patterns()
            except Exception as e:
                log_warning(f"geolocate_census: failure export skipped ({e})")
        else:
            log_info(f"geolocate_census: {remaining:,} rows still pending; run the step again")

        log_info(f"=== geolocate_census complete: {processed:,} processed ===")
        return processed

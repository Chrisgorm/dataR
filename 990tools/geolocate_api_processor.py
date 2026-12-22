#!/usr/bin/env python3
"""geolocate_api_processor.py - Step geolocate_api: geocoding-API tail pass.

Reconstructed: irs990processor.py imported this module but it was never
committed. The work itself already lives in geocoding_api_processor.py
(process_api_pending_records); this is the step entry that
irs990processor.run_geolocate_api() expects.

Input:  Geocoding rows with status 'pending_api' (Census misses).
Output: each row is tried against the enabled services in API_CONFIG
        (Photon, geocode.maps.co or Nominatim, OpenCage, LibreStreet); rows
        none of them match move to 'grok_pending' for geolocate_grok.

Keys: GEOCODE_MAPS_API_KEY (geocode.maps.co) and OPENCAGE_API_KEY. A service
whose probe fails at startup is skipped rather than failing the step.
"""

from __future__ import annotations

from typing import Optional

from database_operations import DatabaseOperations
from geocoding_api_processor import GeocodingAPIProcessor
from logging_utils import log_info


class GeolocateApiProcessor:
    def __init__(self, db_ops: DatabaseOperations):
        self.db_ops = db_ops
        self.geocoder = GeocodingAPIProcessor(db_ops)

    def run(self, max_files: Optional[int] = None) -> int:
        pending = self.geocoder.get_api_total_work()
        if pending == 0:
            log_info("geolocate_api: no pending_api rows; nothing to do")
            return 0
        log_info(f"=== Starting geolocate_api ({pending:,} pending_api rows) ===")
        processed = self.geocoder.process_api_pending_records(max_files=max_files)
        log_info(f"=== geolocate_api complete: {processed:,} processed ===")
        return processed

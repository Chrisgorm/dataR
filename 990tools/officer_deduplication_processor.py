#!/usr/bin/env python3
"""
officer_deduplication_processor.py - first half of the `photos` step.

Officers with the same first name, last name and charity name are one person
filing in several years. The earliest row (lowest uuidv7 officer_id) is the
master and keeps master_id NULL; every other row gets master_id = the master's
officer_id. photo_processor.py relies on exactly that: it looks up photos only
for rows whose master_id IS NULL and copies each result to rows whose master_id
is that officer_id.
"""

from database_operations import DatabaseOperations
from logging_utils import log_info

# Only rows not yet linked are regrouped, so a re-run after new filings attaches
# them to the existing master: its officer_id is older than theirs, so it stays MIN.
_DUPLICATES = """
    SELECT officer_id,
           MIN(officer_id) OVER w AS master_officer_id,
           COUNT(*) OVER w AS group_size
    FROM (
        SELECT o.officer_id,
               LOWER(TRIM(o.first_name)) || '|' || LOWER(TRIM(o.last_name)) || '|' ||
               LOWER(TRIM(c.filer_name)) AS name_key
        FROM Officers o
        JOIN Charities c ON o.charity_id = c.charity_id
        WHERE o.master_id IS NULL
          AND o.first_name IS NOT NULL AND o.last_name IS NOT NULL AND c.filer_name IS NOT NULL
    )
    WINDOW w AS (PARTITION BY name_key)
"""


class OfficerDeduplicationProcessor:
    def __init__(self, db_ops: DatabaseOperations, thread_pool_config=None):
        self.db_ops = db_ops

    def deduplicate_officers(self) -> int:
        """Link duplicate officers to their master. Returns the number of rows linked."""
        to_link = self.db_ops.execute_query(f"""
            SELECT COUNT(*) FROM ({_DUPLICATES})
            WHERE group_size > 1 AND officer_id <> master_officer_id
        """).fetchone()[0]
        if not to_link:
            log_info("No duplicate officers found")
            return 0

        self.db_ops.execute_query(f"""
            UPDATE Officers SET master_id = d.master_officer_id
            FROM ({_DUPLICATES}) d
            WHERE Officers.officer_id = d.officer_id
              AND d.group_size > 1 AND d.officer_id <> d.master_officer_id
        """)
        self.db_ops.commit()
        log_info(f"Officer deduplication linked {to_link} officers to a master")
        return to_link

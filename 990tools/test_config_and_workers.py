"""Where the data lives, and what happens when a worker thread fails."""

import os
import subprocess
import sys

import pytest

import base_processor
from base_processor import BaseProcessor

HERE = os.path.dirname(os.path.abspath(__file__))


def _locations(tmp_path, **env):
    config = tmp_path / "config.env"
    config.write_text("# comment\nIRS990_DATA_DIR=~/from_config\nIRS990_ZIPS_DIR=/zips/config\nXAI_API_KEY=k\n")
    clean = {k: v for k, v in os.environ.items() if not k.startswith("IRS990_")}
    full = {**clean, "HOME": "/home/x", "IRS990_CONFIG": str(config), **env}
    names = ("ZIPS_DIR", "FINAL_DIR", "DB_PATH")
    py = subprocess.run([sys.executable, "-c", "import paths; print(*[getattr(paths, n) for n in %r])" % (names,)],
                        cwd=HERE, env=full, capture_output=True, text=True, check=True).stdout.split()
    sh = subprocess.run(["bash", "-c", ". ./env.sh; echo " + " ".join(f"$IRS990_{n}" for n in names)],
                        cwd=HERE, env=full, capture_output=True, text=True, check=True).stdout.split()
    assert py == sh
    return py


def test_config_file_sets_locations_the_same_way_in_python_and_shell(tmp_path):
    assert _locations(tmp_path) == ["/zips/config", "/home/x/from_config/final",
                                    "/home/x/from_config/final/irs990.duckdb"]


def test_the_environment_wins_over_the_config_file(tmp_path):
    assert _locations(tmp_path, IRS990_DATA_DIR="/scratch", IRS990_ZIPS_DIR="/z") == [
        "/z", "/scratch/final", "/scratch/final/irs990.duckdb"]


class _Processor(BaseProcessor):
    """Four work items through the real threads, with a stand-in for the database."""

    def __init__(self, fail=None):
        self.fail = fail
        self.saved = []
        self.total_objects_saved = self.last_optimize = 0
        self.db_ops = self

    def _get_custom_metrics(self):
        return {}

    def _setup_profiling(self, name):
        return None, 0, None

    def _skip(self, *args, **kwargs):
        pass

    _setup_monitoring = _teardown_profiling = setup_status_gauges = update_pdc_size_gauge = _skip

    def get_progress_config(self, max_files=None):
        return 4, "item", "test"

    def _feed_thread(self, work_queue, max_files, num_producers):
        for i in range(4):
            if self.fail == "feeder" and i == 2:
                raise ValueError("feeder broke")
            work_queue.put(base_processor.WorkUnit.work_item(i))
        for i in range(num_producers):
            work_queue.put(base_processor.WorkUnit.sentinel(i))

    def _process_work_item(self, data):
        if self.fail == "producer" and data == 1:
            raise ValueError("producer broke")
        return data

    def _consumer_worker(self, num_producers):
        sentinels = 0
        while sentinels < num_producers:
            item = self.result_queue.get(timeout=20)
            if item.is_sentinel():
                sentinels += 1
            elif self.fail == "consumer":
                raise ValueError("consumer broke")
            else:
                self.saved.append(item.data)


def test_every_item_reaches_the_consumer():
    p = _Processor()
    p.process_parallel(workers=3)
    assert sorted(p.saved) == [0, 1, 2, 3]


@pytest.mark.parametrize("where", ["feeder", "producer", "consumer"])
def test_a_failed_thread_fails_the_step_instead_of_hanging_or_passing(where):
    with pytest.raises(RuntimeError):
        _Processor(fail=where).process_parallel(workers=3)


@pytest.mark.parametrize("batch_size,sizes", [(10, [1, 1, 1]), (2, [5]), (3, [1, 4, 2])])
def test_a_pipeline_stage_drains_however_its_items_are_batched(batch_size, sizes):
    import time
    from concurrent.futures import ThreadPoolExecutor
    from types import SimpleNamespace
    from pipeline import PipelineStage, WorkUnit

    seen = []
    stage = PipelineStage("s", 1, batch_size, lambda batch: seen.extend(u.data for u in batch) or [])
    stage.pipeline = SimpleNamespace(workunit_class=WorkUnit)
    with ThreadPoolExecutor(1) as executor:
        # queued before the worker starts, so it merges them
        for n in sizes:
            units = [WorkUnit.work_item("s", i) for i in range(n)]
            stage.worker_queue.put(units[0] if n == 1 else WorkUnit.batch("s", units))
        stage.worker_queue.put(WorkUnit.sentinel())
        stage.executor = executor
        stage._start_workers()
        deadline = time.time() + 5
        while stage.worker_queue.unfinished_tasks and time.time() < deadline:
            time.sleep(0.05)
        stage.stop_event.set()
    assert stage.worker_queue.unfinished_tasks == 0
    assert len(seen) == sum(sizes)

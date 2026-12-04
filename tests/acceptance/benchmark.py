"""Benchmark the two claims, from real runs of the real `dayone` CLI, read back from Atlas.

1. LLM calls per setup as memory fills: `--runs` setups one after another, cycling through the seeded hires on one
   machine, starting from empty memory. Each setup is `dayone reset HIRE` (new container, keys and ledger) then
   `dayone start`. LLM calls are `atlas.numbers()`; browser locator reasoning is counted apart (it costs 1 to 3 calls).
2. Crash recovery: one more setup is killed with `kill -9` once `--kill-step` is pending, then `dayone resume`.
   Recovery time is from launching `dayone resume` until it starts new work (its first step_pending), so it covers
   process start, the lease, the container and re-checking every finished step. It is set against a full setup.

    uv run python tests/acceptance/benchmark.py --runs 50
    MONGODB_DB=other uv run python tests/acceptance/benchmark.py --runs 5 --machine debian

It empties memory and every hire's ledger in its database (default dayone_benchmark) first.
"""

from __future__ import annotations

import argparse
import os
import statistics
import tempfile
import time
from datetime import UTC, datetime
from pathlib import Path

BENCHMARK_DB = "dayone_benchmark"
os.environ.setdefault("MONGODB_DB", BENCHMARK_DB)  # before settings() is cached; `dayone` children inherit it

from pymongo import MongoClient  # noqa: E402
from pymongo.database import Database  # noqa: E402

from atlas import EVENT_ORDER, HireNumbers, latest_run_id, numbers, of_type, run_events  # noqa: E402
from dayone.config import settings  # noqa: E402
from dayone.contracts import HIRES, STEP_IDS, EventType, Machine  # noqa: E402
from harness import Agent, EventWatcher, run_cli  # noqa: E402
from measure import duration  # noqa: E402

DEFAULT_RUNS = 50
DEFAULT_KILL_STEP = "t_run_tests"  # the last terminal step: a restart would redo nearly the whole setup


class SetupFailed(RuntimeError):
    pass


def browser_reasoning(db: Database, hire: str) -> int:
    """Locator reasoning in the browser: each costs 1 to 3 LLM calls the step ledger does not count."""
    events = run_events(db, hire, latest_run_id(db, hire))
    return sum(1 for event in of_type(events, EventType.REASONING_STARTED) if "goal" in event.get("data", {}))


def setup(db: Database, log_dir: Path, hire: str, machine: Machine) -> HireNumbers:
    run_cli("reset", hire)
    agent = Agent(log_dir, "start", "--hire", hire, "--machine", machine.value)
    if agent.wait() != 0:
        raise SetupFailed(f"{hire} on {machine} failed:\n{agent.output_tail()}")
    return numbers(db, hire)


def memory_runs(db: Database, log_dir: Path, runs: int, machine: Machine) -> list[HireNumbers]:
    results = []
    print(f"{'run':>4} {'hire':8} {'elapsed':>8} {'errors':>6} {'memory':>6} {'llm':>4} {'browser':>7}")
    for index in range(runs):
        hire = HIRES[index % len(HIRES)]
        row = setup(db, log_dir, hire, machine)
        results.append(row)
        print(
            f"{index + 1:>4} {hire:8} {duration(row.elapsed_s):>8} {row.errors:>6} {row.fixes_from_memory:>6} "
            f"{row.llm_calls:>4} {browser_reasoning(db, hire):>7}",
            flush=True,
        )
    return results


def first_pending_after(db: Database, hire: str, since: datetime) -> datetime:
    event = db.events.find_one(
        {"hire": hire, "type": EventType.STEP_PENDING.value, "ts": {"$gte": since}}, sort=EVENT_ORDER
    )
    if event is None:
        raise SetupFailed(f"resumed {hire} never started a step")
    return event["ts"]


def crash_and_resume(db: Database, log_dir: Path, hire: str, machine: Machine, kill_step: str) -> dict[str, float]:
    run_cli("reset", hire)
    watcher = EventWatcher(db, hire)
    agent = Agent(log_dir, "start", "--hire", hire, "--machine", machine.value)
    started = time.monotonic()
    watcher.wait_for(
        agent,
        f"step_pending for {kill_step}",
        lambda event, _: event["type"] == EventType.STEP_PENDING.value and event.get("step_id") == kill_step,
    )
    agent.kill()
    killed_after_s = time.monotonic() - started

    launched = datetime.now(UTC)
    resumed = Agent(log_dir, "resume", "--hire", hire)
    if resumed.wait() != 0:
        raise SetupFailed(f"resume of {hire} failed:\n{resumed.output_tail()}")
    finished = datetime.now(UTC)
    caught_up = first_pending_after(db, hire, launched)
    return {
        "killed_after_s": killed_after_s,
        "recovery_s": (caught_up - launched).total_seconds(),
        "resume_to_finish_s": (finished - launched).total_seconds(),
    }


def empty(db: Database) -> None:
    run_cli("reset")  # every hire in this database: containers, Gitea keys and ticks, ledgers
    print(f"emptied {db.name}.experiences: {db.experiences.delete_many({}).deleted_count} documents")


def report(results: list[HireNumbers], recovery: dict[str, float], kill_step: str) -> None:
    calls = [row.llm_calls for row in results]
    elapsed = [row.elapsed_s for row in results if row.elapsed_s is not None]
    print(f"\nsetups: {len(results)}")
    print(f"LLM calls, first setup (empty memory): {calls[0]}")
    print(f"LLM calls per setup, mean over all {len(calls)}: {statistics.mean(calls):.2f}")
    if len(calls) > 1:
        print(f"LLM calls per setup, mean after the first: {statistics.mean(calls[1:]):.2f}")
    print(f"setups with any LLM call: {sum(call > 0 for call in calls)}")
    print(f"full setup: first {duration(elapsed[0])}, median {duration(statistics.median(elapsed))}")
    print(
        f"kill -9 at {kill_step} pending ({recovery['killed_after_s']:.0f}s in): resume started new work after "
        f"{recovery['recovery_s']:.1f}s, finished after {recovery['resume_to_finish_s']:.0f}s"
    )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--runs", type=int, default=DEFAULT_RUNS)
    parser.add_argument("--machine", choices=[machine.value for machine in Machine], default=Machine.UBUNTU.value)
    parser.add_argument("--kill-step", choices=STEP_IDS, default=DEFAULT_KILL_STEP)
    args = parser.parse_args()
    machine = Machine(args.machine)

    config = settings()
    client: MongoClient = MongoClient(config.mongodb_uri, tz_aware=True)
    log_dir = Path(tempfile.mkdtemp(prefix="dayone_benchmark_"))
    try:
        db = client[config.mongodb_db]
        print(f"database {db.name}, machine {machine}, logs {log_dir}")
        empty(db)
        results = memory_runs(db, log_dir, args.runs, machine)
        recovery = crash_and_resume(db, log_dir, HIRES[0], machine, args.kill_step)
        report(results, recovery, args.kill_step)
    finally:
        client.close()


if __name__ == "__main__":
    main()

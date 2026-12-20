"""Run unittest modules in isolated worker processes.

The output keeps unittest's failure blocks and final summary format so the CI
failure annotator can consume it unchanged.
"""

from __future__ import annotations

import argparse
import io
import os
import sys
import tempfile
import time
import unittest
from concurrent.futures import ProcessPoolExecutor
from dataclasses import dataclass
from pathlib import Path


@dataclass
class ModuleResult:
    module: str
    tests: int
    skipped: int
    failures: int
    errors: int
    output: str

    @property
    def successful(self) -> bool:
        return not (self.failures or self.errors)


def discover_modules(start_dir: Path) -> list[str]:
    """Return the same importable test modules considered by discover."""
    start_dir = start_dir.resolve()
    modules = []
    for path in sorted(start_dir.rglob("test_*.py")):
        relative = path.relative_to(start_dir).with_suffix("")
        if any(not (start_dir / Path(*relative.parts[:index])).joinpath("__init__.py").exists()
               for index in range(1, len(relative.parts))):
            continue
        modules.append(".".join(relative.parts))
    return modules


def _run_module(module: str, start_dir: str) -> ModuleResult:
    start = Path(start_dir)
    root = str(start.parent)
    if root not in sys.path:
        sys.path.insert(0, root)
    qualified = f"{start.name}.{module}"
    stream = io.StringIO()
    with tempfile.TemporaryDirectory(prefix="dieter-test-", ignore_cleanup_errors=True) as temporary:
        # Several legacy modules import the application and use its default
        # projects.db. Give every module a private copy so concurrent imports
        # cannot seed or mutate the same SQLite file.
        os.environ["DB_PATH"] = str(Path(temporary) / "projects.db")
        suite = unittest.defaultTestLoader.loadTestsFromName(qualified)
        result = unittest.TextTestRunner(stream=stream, verbosity=1).run(suite)
    unexpected = len(result.unexpectedSuccesses)
    return ModuleResult(
        module=module,
        tests=result.testsRun,
        skipped=len(result.skipped),
        failures=len(result.failures) + unexpected,
        errors=len(result.errors),
        output=stream.getvalue(),
    )


def run_modules(modules: list[str], start_dir: Path, workers: int) -> list[ModuleResult]:
    # A fresh process for every task keeps module globals and SQLite singletons
    # isolated across test modules, while max_workers bounds concurrency.
    with ProcessPoolExecutor(max_workers=workers, max_tasks_per_child=1) as pool:
        return list(pool.map(_run_module, modules, [str(start_dir.resolve())] * len(modules)))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--workers", type=int, default=min(os.cpu_count() or 2, 4))
    parser.add_argument("--start-dir", type=Path, default=Path("tests"), help=argparse.SUPPRESS)
    args = parser.parse_args(argv)
    if args.workers < 1:
        parser.error("--workers must be at least 1")

    started = time.monotonic()
    modules = discover_modules(args.start_dir)
    results = run_modules(modules, args.start_dir, args.workers)
    for result in results:
        if not result.successful:
            print(result.output.rstrip())

    tests = sum(result.tests for result in results)
    skipped = sum(result.skipped for result in results)
    failures = sum(result.failures for result in results)
    errors = sum(result.errors for result in results)
    print("-" * 70)
    print(f"Ran {tests} tests in {time.monotonic() - started:.3f}s")
    print()
    if failures or errors:
        details = [f"failures={failures}"] if failures else []
        if errors:
            details.append(f"errors={errors}")
        if skipped:
            details.append(f"skipped={skipped}")
        print(f"FAILED ({', '.join(details)})")
        return 1
    print(f"OK (skipped={skipped})" if skipped else "OK")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

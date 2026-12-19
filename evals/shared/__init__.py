"""Versioned synthetic evaluation shared by Memory, Trainer, and Kitchen."""

from .runner import load_cases, score
from .corrections import CorrectionLedger, MockToolReplay
from .failures import cluster_failures, normalize_failure
from .replay import ReplayFixture, ReplaySandbox, partition_results, run_shadow
from .scorecards import build_scorecards, normalize_trial
from .operations import build_operations_report

__all__ = ["CorrectionLedger", "MockToolReplay", "cluster_failures", "load_cases",
           "normalize_failure", "partition_results", "ReplayFixture", "ReplaySandbox",
           "build_operations_report", "build_scorecards", "normalize_trial", "run_shadow", "score"]


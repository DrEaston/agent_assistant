"""Versioned synthetic evaluation shared by Memory, Trainer, and Kitchen."""

from .runner import load_cases, score

__all__ = ["load_cases", "score"]


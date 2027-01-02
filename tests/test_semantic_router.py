"""Offline semantic routing checks. No model or optional dependencies required."""
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

from core.chat.lab_scoring import clean_scorecard
from scripts.ask_deeter_bakeoff import semantic_router as semantic


class SemanticTests(unittest.TestCase):
    def test_stub_scorecard_and_breakdown(self):
        with tempfile.TemporaryDirectory() as out, patch.dict(sys.modules, {"torch": None, "transformers": None}):
            card = semantic.main(["--stub", "--out", out])
            report = json.loads((Path(out) / "semantic_router.json").read_text())
            self.assertEqual(report, semantic.run_semantic(stub=True))
            self.assertEqual(json.loads((Path(out) / "scorecard.json").read_text()), card)
        self.assertEqual(clean_scorecard(card, "ask_semantic_router"), card)
        self.assertEqual(set(card), {"semantic_prototype", "semantic_linear", "semantic_cascade"})
        for name, metrics in card.items():
            self.assertTrue({"first", "top3", "args", "clarify_precision", "clarify_recall",
                             "unwanted_write_rate", "unwanted_read_rate", "p50_ms", "p95_ms"} <= metrics.keys())
            self.assertEqual(metrics["cases"], 67)  # 32 standard and 35 hard, including three run notes
            groups = report["breakdown"][name]
            self.assertEqual(groups["standard"]["cases"], 32)
            self.assertEqual(sum(g["cases"] for k, g in groups.items() if k != "overall"), metrics["cases"])
        self.assertGreater(card["semantic_cascade"]["escalation_rate"], 0)

    def test_missing_model_stops_before_import(self):
        with patch.dict(os.environ, {"DIETER_KIWI_EMBED_MODEL": ""}):
            with self.assertRaisesRegex(SystemExit, "DIETER_KIWI_EMBED_MODEL"):
                semantic.local_encoder()

    def test_both_loaders_are_local_only(self):
        torch, hf = Mock(), Mock()
        torch.cuda.is_available.return_value = False
        torch.inference_mode.return_value = lambda fn: fn
        with tempfile.TemporaryDirectory() as directory, patch.dict(sys.modules, torch=torch, transformers=hf), \
                patch.dict(os.environ, DIETER_KIWI_EMBED_MODEL=directory, HF_HUB_OFFLINE="0"):
            semantic.local_encoder()
            self.assertEqual(os.environ["HF_HUB_OFFLINE"], "1")
            for loader in (hf.AutoModel, hf.AutoTokenizer):
                loader.from_pretrained.assert_called_once_with(directory, local_files_only=True, trust_remote_code=False)

    def test_margin_fallback_and_policy(self):
        train = [{"prompt": label, "expected": label} for label in semantic.LABELS]
        encoder = Mock(return_value=[1., 0.])
        router = semantic.SemanticRouter(encoder, train)
        router.weights = [[0., 0.] for _ in semantic.LABELS]
        row = {"prompt": "Show my shoes"}
        result, _, top = router.predict(row, "cascade")
        self.assertTrue(result.escalated)
        self.assertEqual(result.ranked, ["clarify"])
        self.assertEqual(len(top), 3)
        router.weights[semantic.LABELS.index("shoe_mileage")] = [10., 0.]
        self.assertEqual(router.predict(row, "cascade")[0].ranked[0], "shoe_mileage")
        encoder.reset_mock()
        for mode in ("prototype", "linear", "cascade"):
            for unsafe in (dict(row, allowed=False), {"prompt": "Delete my shoes"}):
                self.assertEqual(router.predict(unsafe, mode)[0].ranked, ["clarify"])
        encoder.assert_not_called()

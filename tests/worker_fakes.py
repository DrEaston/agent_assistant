"""Keep builds with injected runners local even inside a live worker (Studio #452)."""

import os
from unittest.mock import patch


def isolate_worker(test, worker):
    test.enterContext(patch.dict(os.environ, DIETER_CODEX_INTERACTIVE="0"))
    test.enterContext(patch.object(worker, "run_interactive",
                                   side_effect=AssertionError("Unexpected interactive Codex launch")))
    test.enterContext(patch.object(worker.urllib.request, "urlopen",
                                   side_effect=AssertionError("Unexpected worker HTTP request")))

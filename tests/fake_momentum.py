"""A fake Momentum for the macOS check of the background service: serves the same mock pages as the tests, on a free
local port (or the port given as the second argument), and writes that port to the file given as the first argument. Nothing real is contacted."""
import sys
import threading
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from tests.test_always_on import TaskMomentum  # noqa: E402
from tests.test_client_path import serve  # noqa: E402

if __name__ == "__main__":
    server = serve(TaskMomentum(), int(sys.argv[2]) if len(sys.argv) > 2 else 0)
    Path(sys.argv[1]).write_text(str(server.server_port), encoding="utf-8")
    print("fake Momentum on port", server.server_port, flush=True)
    threading.Event().wait()

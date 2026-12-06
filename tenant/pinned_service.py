"""Run a current tenant service with the engine from a verified release root."""
from pathlib import Path
import runpy
import sys


if __name__ == "__main__":
    runtime, service, *args = sys.argv[1:]
    if service not in ("app.py", "watchdog.py"):
        sys.exit("unknown tenant service")
    # Engine imports its pinned broker, WASM host and connector modules together.
    # Return to the current installation for owner authentication and supervision.
    sys.path.insert(0, runtime)
    import engine
    sys.path.pop(0)
    service_path = Path(__file__).with_name(service)
    sys.argv = [str(service_path), *args]
    runpy.run_path(str(service_path), run_name="__main__")

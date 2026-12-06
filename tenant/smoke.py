"""Verify the staged runtime, optionally validating a tenant's registered closures."""
from pathlib import Path
import sys
from tempfile import TemporaryDirectory

from engine import Engine, init
from runtime import environment


if __name__ == "__main__":
    environment()  # read runtime files and execute the installed Node interpreter
    if sys.argv[1:]:
        Engine(Path(sys.argv[1])).validate()
    else:
        with TemporaryDirectory() as work:
            root = Path(work) / "tenant"
            init(root, 3600)
            Engine(root).validate()
    print("smoke-ok")

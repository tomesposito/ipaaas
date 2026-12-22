#!/bin/sh
set -eu
cd "$(dirname "$0")"
if [ ! -x .venv/bin/python ]; then
    echo "Set up the local console using serverless/README.md first." >&2
    exit 1
fi
exec .venv/bin/python console.py

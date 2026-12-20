#!/bin/bash
set -euo pipefail
python3 -m unittest discover -s ops
for script in ops/*.sh; do bash -n "$script"; done
docker build --progress=plain -t lumine:test .
bash ops/test_image.sh

#!/bin/sh
# Mount a disposable source snapshot in the official interpreter. No server startup.
set -eu
cd "$(dirname "$0")/.."
image=jxxghp/moviepilot-v3:3.4.0@sha256:73aaaf5a05c18f1748fe1742662a7ed646f0eeefe899f16e68b955b77309c18f
data=$(docker volume create)
trap 'docker volume rm "$data" >/dev/null' EXIT
trap 'exit 1' INT TERM
COPYFILE_DISABLE=1 tar -cf - plugin deploy/setup.py tests/v3/pilipala |
    docker run --rm -i --network none -v "$data:/snapshot" --entrypoint tar "$image" -xf - -C /snapshot
docker run --rm -i --network none --tmpfs /config -e CONFIG_DIR=/config \
    -e PLUGIN_LOCAL_REPO_PATHS=/snapshot/plugin -e AUTO_UPDATE_RESOURCE=false -e MOVIEPILOT_AUTO_UPDATE=false \
    -v "$data:/snapshot:ro" --mount "type=volume,src=$data,dst=/app/app/plugins/pilipala,volume-subpath=plugin/plugins.v3/pilipala,readonly" \
    --entrypoint /opt/venv/bin/python "$image" -B - <<'PY'
import runpy
from pathlib import Path
count = 0
for suite in sorted(Path('/snapshot/tests/v3/pilipala').glob('test_*.py')):
    for name, case in runpy.run_path(str(suite)).items():
        if name.startswith("test_"):
            case()
            print("ok", name, flush=True)
            count += 1
assert count
print("MoviePilot tests passed", count)
PY

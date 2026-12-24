#!/bin/zsh
set -eu
cd "${0:A:h}"
export PATH="/opt/homebrew/bin:/usr/local/bin:$PATH"
if [[ -d ../../work/models/Sidon-Predictor.mlpackage ]]; then
  export MODEL_DIR="${MODEL_DIR:-$PWD/../../work/models}"
fi
url=http://127.0.0.1:8000
if curl -fsS "$url/health" 2>/dev/null | grep -q '"ok":true'; then
  open "$url"
  exit 0
fi
echo "Starting Clipwave. Keep this window open while using the app."
(
  for i in {1..120}; do
    if curl -fsS "$url/health" >/dev/null 2>&1; then
      open "$url"
      exit 0
    fi
    sleep 1
  done
) &
exec uv run --python 3.12 --with-requirements requirements.txt uvicorn server:app --host 127.0.0.1 --port 8000 --no-access-log

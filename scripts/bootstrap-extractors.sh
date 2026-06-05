#!/usr/bin/env bash
# One-time: PDF/DOCX → agent markdown extractors (stored outside OneDrive venv)
set -euo pipefail
DEST="${HOME}/.brightspace-mcp/extractor-deps"
mkdir -p "$DEST"
python3 -m pip install pypdf mammoth --target "$DEST" --upgrade -q
python3 -c "import sys; sys.path.insert(0,'$DEST'); import pypdf, mammoth; print('OK: extractors ready at', '$DEST')"

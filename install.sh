#!/usr/bin/env bash
# OHP global installer for Linux/macOS.
#   curl -fsSL https://raw.githubusercontent.com/jacknavodari/simplest-harnes-for-ollama-models-/main/install.sh | bash
# Installs to ~/.local/share/ohp with an `ohp` launcher in ~/.local/bin,
# so you can run `ohp` or `ohp --web` from any folder. Re-run to update.
set -euo pipefail
INSTALL_DIR="${OHP_INSTALL_DIR:-$HOME/.local/share/ohp}"
BIN_DIR="${OHP_BIN_DIR:-$HOME/.local/bin}"
ZIP_URL="https://codeload.github.com/jacknavodari/simplest-harnes-for-ollama-models-/zip/refs/heads/main"

command -v python3 >/dev/null || { echo "[ERROR] python3 not found."; exit 1; }
command -v ollama >/dev/null || echo "[!] Ollama not found - install from https://ollama.com/download"

TMP="$(mktemp -d)"; trap 'rm -rf "$TMP"' EXIT
if [ -f "./agent.py" ] && [ -f "./install.sh" ]; then
  echo "Installing OHP from local folder..."
  SOURCE="."
else
  echo "Downloading OHP from GitHub..."
  curl -fsSL "$ZIP_URL" -o "$TMP/ohp.zip"
  python3 -m zipfile -e "$TMP/ohp.zip" "$TMP"
  SOURCE="$(find "$TMP" -mindepth 1 -maxdepth 1 -type d | head -1)"
fi
mkdir -p "$INSTALL_DIR" "$BIN_DIR"
cp -R "$SOURCE"/. "$INSTALL_DIR"/
rm -rf "$INSTALL_DIR/__pycache__" "$INSTALL_DIR/tools/__pycache__"
cat > "$BIN_DIR/ohp" <<EOF
#!/usr/bin/env bash
exec python3 "$INSTALL_DIR/agent.py" "\$@"
EOF
chmod +x "$BIN_DIR/ohp"
case ":$PATH:" in
  *":$BIN_DIR:"*) ;;
  *) echo "[!] $BIN_DIR is not on your PATH - add: export PATH=\"$BIN_DIR:\$PATH\"" ;;
esac
echo ""
echo "OHP installed. In any folder run:  ohp   or   ohp --web"
echo "Each folder keeps its own conversation in .ohp/ - add an AGENT.md for project instructions."

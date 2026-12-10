#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")"
APP="$HOME/Library/Application Support/AutoClip"
BUNDLE="$HOME/Applications/AutoClip.app"
export PATH="/opt/homebrew/bin:/usr/local/bin:$PATH"
if nc -z 127.0.0.1 8000; then
  echo "Close the app using port 8000 (including an earlier AutoClip server), then run this installer again."
  exit 1
fi
if ! command -v brew >/dev/null; then
  echo "Install Homebrew from https://brew.sh and run this installer again."
  exit 1
fi
brew install python@3.11 ffmpeg-full
brew link --force --overwrite ffmpeg-full
brew install deno || echo "For full YouTube support, install Deno or Node 22 or later."
BREW_PYTHON="$(brew --prefix python@3.11)/bin/python3.11"
# Some current dependencies publish Apple Silicon wheels but build from source
# on Intel. Check the Python we actually install into, including Rosetta setups.
# Native CI built cryptography and sentencepiece; a clean Mac needs their build
# tools explicitly rather than relying on a developer's existing toolchain.
if [ "$("$BREW_PYTHON" -c 'import platform; print(platform.machine())')" = "x86_64" ]; then
  echo "Installing Intel Mac build tools for Python media dependencies. The first installation can take several minutes."
  brew install rust cmake pkgconf openssl@3
  export OPENSSL_DIR="$(brew --prefix openssl@3)"
  export PATH="$(brew --prefix rust)/bin:$(brew --prefix cmake)/bin:$(brew --prefix pkgconf)/bin:$PATH"
  export PKG_CONFIG_PATH="$OPENSSL_DIR/lib/pkgconfig${PKG_CONFIG_PATH:+:$PKG_CONFIG_PATH}"
fi
mkdir -p "$APP" "$BUNDLE/Contents/MacOS"
"$BREW_PYTHON" -m venv "$APP/venv"
"$APP/venv/bin/python" -m pip install --upgrade pip
"$APP/venv/bin/python" -m pip install "$PWD/app"
PY="$APP/venv/bin/python"
"$PY" -m autoclip.desktop_setup choose
MODEL="$("$PY" -m autoclip.desktop_setup local-model)"
if [ -n "$MODEL" ]; then
  if ! command -v ollama >/dev/null; then
    brew install ollama || echo "Ollama installation failed. You can configure a provider in AutoClip Settings."
  fi
  if command -v ollama >/dev/null; then
    if ! curl -fsS --max-time 2 http://127.0.0.1:11434/api/tags >/dev/null 2>&1; then
      nohup ollama serve >>"$APP/ollama.log" 2>&1 &
      for _ in $(seq 1 30); do curl -fsS --max-time 2 http://127.0.0.1:11434/api/tags >/dev/null 2>&1 && break; sleep 1; done
    fi
    if [[ "$MODEL" =~ ^[a-zA-Z0-9][a-zA-Z0-9_.:/-]*$ ]] && ! ollama show "$MODEL" >/dev/null 2>&1; then
      ollama pull "$MODEL" || echo "The model download failed. Open Settings to choose another provider."
    fi
  fi
fi
install -m 755 Launch-AutoClip "$BUNDLE/Contents/MacOS/AutoClip"
cat > "$BUNDLE/Contents/Info.plist" <<'PLIST'
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
<key>CFBundleExecutable</key><string>AutoClip</string>
<key>CFBundleIdentifier</key><string>com.autoclip.studio</string>
<key>CFBundleName</key><string>AutoClip</string>
<key>CFBundlePackageType</key><string>APPL</string>
<key>CFBundleVersion</key><string>2026.12.10</string>
</dict></plist>
PLIST
if [ -d "$HOME/Desktop" ]; then
  cat > "$HOME/Desktop/AutoClip.command" <<'LAUNCH'
#!/bin/bash
open "$HOME/Applications/AutoClip.app"
LAUNCH
  chmod +x "$HOME/Desktop/AutoClip.command"
fi
open "$BUNDLE"

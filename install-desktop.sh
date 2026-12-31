#!/usr/bin/env bash
set -euo pipefail
cd -- "$(dirname -- "$0")"
app_dir="$(pwd)"
target="${XDG_DATA_HOME:-$HOME/.local/share}/applications"
icon_dir="${XDG_DATA_HOME:-$HOME/.local/share}/icons/hicolor/scalable/apps"
mkdir -p "$target" "$HOME/.local/bin" "$icon_dir"
install -m 644 "$app_dir/meetscribe.svg" "$icon_dir/meetscribe.svg"
ln -sfn "$app_dir/run.sh" "$HOME/.local/bin/meetscribe"
# Desktop launchers need an absolute executable path.
python3 - "$app_dir/MeetScribe.desktop" "$target/MeetScribe.desktop" "$HOME/.local/bin/meetscribe" <<'PY'
import pathlib, sys
source, target, executable = sys.argv[1:]
escaped = executable.replace("\\", "\\\\").replace('"', '\\"').replace("`", "\\`").replace("$", "\\$").replace("%", "%%")
text = pathlib.Path(source).read_text().replace("Exec=meetscribe", 'Exec="' + escaped + '"')
pathlib.Path(target).write_text(text)
PY
if command -v desktop-file-validate >/dev/null; then
  desktop-file-validate "$target/MeetScribe.desktop"
fi
if command -v update-desktop-database >/dev/null; then
  update-desktop-database "$target"
fi
echo "Ярлик встановлено: $target/MeetScribe.desktop"

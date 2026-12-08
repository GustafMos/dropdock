#!/bin/sh
# Installs dropdock for the current user: ~/.local/opt/dropdock, a `dropdock` command in ~/.local/bin and
# a menu entry. Run from the unpacked folder:  ./install.sh      Remove it again:  ./install.sh --uninstall
set -e
here=$(cd "$(dirname "$0")" && pwd)
opt="$HOME/.local/opt/dropdock"
bin="$HOME/.local/bin"
apps="${XDG_DATA_HOME:-$HOME/.local/share}/applications"

if [ "$1" = "--uninstall" ]; then
  rm -rf "$opt" "$bin/dropdock" "$apps/dropdock.desktop"
  echo "dropdock removed."
  exit 0
fi

rm -rf "$opt"
mkdir -p "$opt" "$bin" "$apps"
cp -R "$here/dropdock/." "$opt/"
ln -sf "$opt/dropdock" "$bin/dropdock"
cat > "$apps/dropdock.desktop" <<EOF
[Desktop Entry]
Type=Application
Name=dropdock
Comment=Receive big files from other devices
Exec=$opt/dropdock
Terminal=false
Categories=Network;FileTransfer;
EOF
echo "dropdock installed. Start it from your app menu, or run: dropdock"
case ":$PATH:" in *":$bin:"*) ;; *) echo "(add $bin to your PATH to use the dropdock command)";; esac

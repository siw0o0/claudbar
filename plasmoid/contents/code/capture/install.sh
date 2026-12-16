#!/bin/sh
# Lets claudbar-capture take shots of Claude's window (and only Claude's: the program refuses
# any other window) through KWin, with no dialog. It is installed root-owned, so no other program
# can take its place, and named in a desktop file that KWin reads for its screenshot permission.
# Run with sudo:  sudo ./install.sh      Remove:  sudo ./install.sh remove
set -eu
here=$(cd "$(dirname "$0")" && pwd)
if [ "${1:-}" = remove ]; then
  rm -f /usr/libexec/claudbar/claudbar-capture /usr/share/applications/claudbar-capture.desktop
  rm -rf /usr/local/lib/claudbar; rm -f /usr/local/share/applications/claudbar-capture.desktop
  echo "claudbar-capture removed."
  exit 0
fi
[ -x "$here/claudbar-capture" ] || gcc -O2 -Wall -o "$here/claudbar-capture" "$here/claudbar-capture.c" $(pkg-config --cflags --libs gio-2.0 gio-unix-2.0)
# In folders only root may write all the way up (/usr/local is often the user's).
install -d -m 0755 -o root -g root /usr/libexec/claudbar
rm -rf /usr/local/lib/claudbar; rm -f /usr/local/share/applications/claudbar-capture.desktop
install -m 0755 -o root -g root "$here/claudbar-capture" /usr/libexec/claudbar/claudbar-capture
cat > /usr/share/applications/claudbar-capture.desktop <<DESKTOP
[Desktop Entry]
Type=Application
Name=Claudbar capture
Comment=Shots of Claude's window for Claudbar's voice bubble (Claude's windows only)
Exec=/usr/libexec/claudbar/claudbar-capture
NoDisplay=true
X-KDE-DBUS-Restricted-Interfaces=org.kde.KWin.ScreenShot2
DESKTOP
echo "claudbar-capture installed. Now, as yourself (no sudo): kbuildsycoca6"

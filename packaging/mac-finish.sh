#!/bin/sh
# Completes the app PyInstaller built: the version, and the sentence macOS shows when it asks whether dropdock
# may find devices on the local network. Then signs it again (ad hoc), since the change breaks the signature.
#     sh packaging/mac-finish.sh path/to/dropdock.app 0.2.0
set -e
plist="$1/Contents/Info.plist"
plutil -replace CFBundleShortVersionString -string "$2" "$plist"
plutil -replace CFBundleVersion -string "$2" "$plist"
plutil -replace NSLocalNetworkUsageDescription -string \
  "dropdock lists the devices on your network so you can choose which ones may send you files." "$plist"
codesign --force --deep --sign - "$1"
codesign --verify --deep --strict "$1"

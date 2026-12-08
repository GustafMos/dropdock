## Download

| Computer | File |
|---|---|
| Windows | `dropdock-…-windows-setup.exe` (or the portable `.zip`) |
| Mac with Apple chip (M1 and newer) | `dropdock-…-macos-arm64.dmg` |
| Mac with Intel chip | `dropdock-…-macos-intel.dmg` |
| Linux (Debian, Ubuntu, Mint) | `dropdock_…_amd64.deb` |
| Linux (any) | `dropdock-…-linux-x64.tar.gz`, unpack and run `./install.sh` |

You only need this on the computer that **receives** the files. The sending device just opens the link in a browser.

**First start:** the apps aren't signed yet, so your system will warn once.
- **Windows:** "Windows protected your PC" → *More info* → *Run anyway*. Allow dropdock through the firewall when asked.
- **Mac:** open the app once, then *System Settings → Privacy & Security → Open Anyway*. If macOS says the app is damaged, run `xattr -cr /Applications/dropdock.app` in Terminal.

# VPNRank

A Linux desktop dashboard and CLI for finding Proton VPN servers that work on your network. Check logins in parallel, compare download speeds, star favorites and reconnect from a ranked list. Independent project, unaffiliated with Proton.

## Install on Linux x86-64

1. [Download VPNRank-x86_64.AppImage](https://github.com/Elkaroui/Proton-VPN-Rank/releases/latest/download/VPNRank-x86_64.AppImage). The release also includes a SHA-256 checksum.
2. In file properties, allow execution as a program. Double-click to open the dashboard.
3. To add VPNRank to your applications menu, run these commands once from the download folder.

```sh
chmod +x VPNRank-x86_64.AppImage
./VPNRank-x86_64.AppImage --install
```

The installer copies the image to ~/Applications and adds a per-user menu entry. Repeat to update. Run as your regular desktop user.

The AppImage bundles VPNRank and the compiled Blood ranking engine. It uses the system Python 3, GTK 3, D-Bus and NetworkManager. Use a recent Linux distribution with glibc 2.34 or newer, OpenVPN 2.6 with --bind-dev support, and a working desktop keyring. Example dependency commands follow.

**Arch Linux**

```sh
sudo pacman -S --needed python python-gobject dbus-python gtk3 networkmanager networkmanager-openvpn openvpn iproute2 curl
```

**Ubuntu 24.04**

```sh
sudo apt install python3 python3-gi python3-dbus gir1.2-gtk-3.0 network-manager network-manager-openvpn-gnome openvpn iproute2 curl
```

## First setup on each computer

1. Sign in to the official Proton VPN Linux client and refresh its server list. VPNRank reads ~/.cache/Proton/VPN/serverlist.json. A connected Proton CLI session is optional. Changes to the client's cache format may affect compatibility.
2. This version expects a specific template. Download the **CH-UK#2 Secure Core OpenVPN UDP** configuration from your Proton account. Your plan must include access to this profile. Import it into NetworkManager and name the connection exactly `ch-uk-02.protonvpn.udp`.
3. Enter the separate OpenVPN username and password from Proton, save them for your user and test the connection in NetworkManager. Keep the imported certificate and TLS key files in place.
4. Open VPNRank and click **Refresh**. No credentials, profiles or previous measurements are included in the download.

## Compare servers

- **Find servers** checks real OpenVPN logins via your physical network interface. The checks leave the active tunnel in place. The VPN endpoints see your direct connection. Start with a small country selection and low parallelism. If authentication fails, the scan stops and keeps completed results.
- Select working servers and click **Test selected**. Speed tests switch VPNs one at a time and download 2 MB per sample from Cloudflare. Other applications may use your regular connection between trials. Verify the active VPN afterward as restoration can fail.
- Compare the successful sample count, median download rate and worst TCP connection time. The score penalizes slow samples, failed transfers and high latency. A successful login alone says little about speed.
- Use **Stop** and wait for cleanup before closing. Preferences, favorites and measurements stay in ~/.local/state/vpnrank. Clearing the selection keeps measurements.

## Build from source

Install [Blood](https://blood-lang.org/) and the desktop dependencies above. The optional monitor uses systemd user services.

```sh
blood check
blood test
blood build -o rank
python3 -m unittest
python3 desktop.py
./vpn --help
```

Run `./packaging/build.sh` on x86-64 Linux with Bash, curl, sha256sum and rsvg-convert installed. The script checks the AppImage tools against pinned SHA-256 digests and produces the image and checksum in dist/. If the upstream continuous builds change, verify new digests before updating the pins. The packaged CLI is available via `./VPNRank-x86_64.AppImage --cli --help`.

Licensed under [Apache 2.0](LICENSE).

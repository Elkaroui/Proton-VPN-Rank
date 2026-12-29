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
- Choose **Compare servers**, select working servers and click **Test selected**. Speed tests switch VPNs one at a time and download 2 MB per sample from Cloudflare. Other applications may use your regular connection between trials. Verify the active VPN afterward as restoration can fail.
- Compare the successful sample count, median download rate and worst TCP connection time. The score penalizes slow samples, failed transfers and high latency. A successful login alone says little about speed.
- Use **Stop** and wait for cleanup before closing. Preferences, favorites and measurements stay in ~/.local/state/vpnrank. Clearing the selection keeps measurements.

## Export to a phone

VPNRank uses **OpenVPN UDP**, including on port 51820. Click **Export** on the active VPNRank connection or the save icon next to any server. A row exports the checked IP and port. The original Swiss profile uses all its configured addresses when exported from the connection card.

- **Save .ovpn** creates a standalone profile. Transfer it privately to your phone. The profile contains the CA certificate and shared TLS key. Keep it private. Your username and password are excluded.
- **Show QR code for 2 minutes** requires the optional `qrencode` program. Use only on a trusted private network. The computer and phone must be on the same IPv4 subnet. Choose your Wi-Fi or Ethernet adapter, scan with the phone camera and tap **Download .ovpn**. The link uses unencrypted HTTP, serves one download and stops when you close the QR dialog or after two minutes. If local traffic is blocked, use the file option.
- In [OpenVPN Connect](https://openvpn.net/connect-docs/import-profile/), choose **My Profiles → + → Upload File**. Enter your [Proton OpenVPN credentials](https://protonvpn.com/support/login-problems) inside the app. The download page never asks for credentials. The file is incompatible with WireGuard.

## Mini mode and tray

Select **Mini mode** or launch with `--mini`. Search by city, country, server, ID or IP. The star beside search filters favorites. Stars on individual rows update favorites in both windows. Sort by score, speed or TCP latency, then click the arrow to review a connection before switching. **Dashboard** or closing the mini window returns to the full server list.

On desktops with a StatusNotifier tray and the optional AyatanaAppIndicator3 or AppIndicator3 Python GI binding, the down arrow hides VPNRank in the tray. Use the tray menu to show either window or quit. The dashboard's close button quits the app. If tray support is unavailable, both windows still work and the hide button stays hidden. Country flags use your system emoji font.

## Dashboard tips

- **Compare servers** reveals checkboxes, score and last check time. **Select top 5** replaces your selection with up to five eligible servers in the current view. Use the search box, filters and sort order first.
- **Activity** shows timestamped events from the current session. Search, filter to Issues, pause Follow latest or copy visible entries. Review copied text for IP addresses before sharing. Only the latest 600 events are kept. Clear log leaves your saved measurements untouched.
- After a successful **Connect**, closing the window leaves NetworkManager in charge of the connection. Use **Disconnect** to end it. Wait for active tasks to finish or press **Stop** and wait for cleanup before closing. Temporary connections are not configured to reconnect after a reboot.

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

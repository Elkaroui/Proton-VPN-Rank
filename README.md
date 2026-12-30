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

The AppImage bundles VPNRank and the compiled Blood ranking engine. It uses the system Python 3, GTK 3, D-Bus and NetworkManager. Use a recent Linux distribution with glibc 2.34 or newer, OpenVPN 2.6 with --bind-dev support, and a running Secret Service keyring such as GNOME Keyring. Example dependency commands follow.

**Arch Linux**

```sh
sudo pacman -S --needed python python-gobject dbus-python gtk3 networkmanager networkmanager-openvpn openvpn iproute2 curl libsecret gnome-keyring
```

**Ubuntu 24.04**

```sh
sudo apt install python3 python3-gi python3-dbus gir1.2-gtk-3.0 network-manager network-manager-openvpn-gnome openvpn iproute2 curl gir1.2-secret-1 gnome-keyring
```

## Update VPNRank

In version 0.3.1 and later, open **Settings → Updates → Check for updates**. You can enable **Check GitHub daily while VPNRank is open** and click **Save settings**. Background checks are off by default. Checks use the current internet connection to contact GitHub, without sending VPN credentials. An **Update available** button appears on the dashboard when a newer stable release is found.

Choose **Install version** and confirm the file path. VPNRank downloads the Linux x86-64 AppImage, verifies its size and SHA-256 digest against GitHub release metadata and replaces the current file. Quit VPNRank completely and reopen it to start the new version. The updater leaves saved settings, credentials, results and the active VPN alone. Wait for speed tests and other VPN operations to finish before installing.

For versions before 0.3.1, source builds or read-only installations, download the AppImage from [GitHub releases](https://github.com/Elkaroui/Proton-VPN-Rank/releases/latest). Run the installation command above again if you use the applications menu.

## First setup on each computer

**You can start disconnected.** VPNRank needs no active VPN, Proton CLI sign-in, Swiss server or preconfigured NetworkManager profile.

1. Open VPNRank. If you see **Proton OpenVPN settings detected**, skip straight to your credentials. VPNRank found a matching CA certificate and shared TLS key in the installed Proton Linux libraries and verified both fingerprints. It does not export a CLI session or read your Proton account password.
2. If the libraries are missing or incompatible, choose one trusted [Proton Linux OpenVPN UDP profile](https://protonvpn.com/support/vpn-config-download) or a VPNRank `.ovpn` export from another computer. Click **Continue**. VPNRank checks the root certificate, copies the connection data into private local storage and ignores scripts. You can also choose **Import .ovpn instead** after automatic detection.
3. Enter your separate [Proton OpenVPN username and password](https://protonvpn.com/support/login-problems) once in the window. VPNRank saves both in your desktop keyring. Automatic setup reads the plan from Proton’s cached server list when available. Choose **Paid plan** if you have Plus access and no cached plan. File import defaults to **Free servers**.
4. Click **Finish setup → Open dashboard → Find servers**. Setup saves settings without connecting. The first scan checks your login. Choose **Connect** on a successful result.

Automatic setup prefers the local Proton server list. If that list is unavailable, the optional [Gluetun server list](https://github.com/qdm12/gluetun-servers/blob/HEAD/pkg/servers/protonvpn.json) from GitHub supplies server addresses. VPNRank sends no VPN credentials to GitHub. The community list can lag behind Proton and has no live load data. **Refresh** rereads the local list or retries the enabled download. A failed refresh keeps the saved list.

If neither source is reachable, import a UDP file and uncheck the download option. VPNRank can then check just the addresses and ports in that file. File import with downloads enabled tries Gluetun first and falls back to the file.

### Where is my OpenVPN login?

Open **Settings → Connection** to see whether VPNRank uses your desktop keyring or the original NetworkManager profile. **Check saved login** checks local access without contacting Proton or displaying either field. If your login is stored in the keyring, choose **Change OpenVPN setup → Replace saved login** to update it. You can also change the plan or profile without retyping your login.

**Refresh** reads server addresses without an OpenVPN login. **Find servers** uses your saved Proton OpenVPN credentials for each new login check. A successful check means the server accepted the login at that time. Cached results require no new login. **Connect** and **Test selected** use the same login. **Test speed** on an already connected VPN measures that tunnel without opening a Proton session.

The CLI shares the desktop configuration. Existing installations can keep the original NetworkManager profile and Proton cache or choose **Set up a separate VPNRank login**. The legacy Swiss control commands and official-client commands still require their original setup.

## Smart scan and Quick compare

1. Open **Find servers** and choose **Smart scan**. Set the number of successful logins to find (default 5, range 1–50), optionally pick countries, then click **Start checks**. The current VPN stays connected. Checks use your regular network and saved OpenVPN login.
2. Open **Servers** or **Favorites** and click **Quick compare**. It chooses up to five distinct IPs from visible servers with a successful login in the last 24 hours. Use search to narrow the list. If you check boxes in **Compare servers**, only visible checked servers are eligible.
3. Review the shortlist before switching. VPNRank rechecks logins in parallel, then tests one server at a time with two 2 MB downloads each (up to 20 MB total). Switching can expose traffic outside the VPN. VPNRank tries to restore your starting connection afterward. Check **Activity** for the best server that completed every sample. You can connect to it from the server list.

Smart scan skips addresses checked within the last hour and uses the past week of results from this computer. It tries reliable speed results first, then successful logins without speed results. Login time helps break ties. New addresses are spread across countries, with recent failures tried last. A scan ends when it reaches the goal or runs out of candidates. If Proton rejects authentication, it stops early. Save a default goal in **Settings → Scan defaults**.

Quick compare keeps unfinished manual comparisons available under **Resume tests**. From the command line, preview either plan without a login or switch, or review the most recent quick comparison.

```sh
./vpn scan --smart 5 --dry-run
./vpn speed --quick --dry-run
./vpn results --quick
```

## Compare servers

You can start from a saved personal VPN in the Linux network menu. No Swiss connection is required.

- **Test speed** in the connection card measures the current tunnel without switching.
- **Compare servers → Test selected** asks before disconnecting your personal VPN. VPNRank rechecks the selected servers first. If any pass, it switches, measures them and asks NetworkManager to reconnect your original profile, even for one selection or after **Stop**. NetworkManager uses that profile’s own credentials and may prompt for them.
- **Connect** leaves the new Proton server connected on success. If the switch fails, VPNRank tries to return to the starting personal VPN.

Switching can expose regular network traffic. Check the Linux network menu after testing. If reconnection fails, reconnect manually. VPNRank leaves multiple VPNs, temporary external profiles and standalone tunnels alone. You can pause those in their own apps before starting a comparison.

- **Find servers** checks real OpenVPN logins via your physical network interface. The checks leave the active tunnel in place. The VPN endpoints see your direct connection. Start with a small country selection and low parallelism. If authentication fails, the scan stops and keeps completed results.
- Speed tests switch servers one at a time and download 2 MB per sample from Cloudflare. Without a personal VPN, **Test selected** leaves a single selected server connected on success. **Quick compare** always attempts to return to the starting connection.
- Compare the successful sample count, median download rate and worst TCP connection time. The score penalizes slow samples, failed transfers and high latency. A successful login alone says little about speed.
- Use **Stop** and wait for cleanup before closing. Preferences, favorites and measurements stay in ~/.local/state/vpnrank. Clearing the selection keeps measurements.

## Personal VPNs

Open **Personal** to see persistent VPN and WireGuard connections saved in NetworkManager. You can close the Proton setup wizard if you only use personal profiles. To add a connection, import a trusted profile in your Linux network settings and click **Reload profiles**. The dashboard shows tunnel traffic counters for the current IPv4 route. **Test speed** measures download speed and TCP connection time.

**Connect** asks before switching. The app checks that the starting profile is unchanged, asks NetworkManager to activate the selected profile, and tests a 2 MB download over the tunnel. On failure or cancellation it tries to restore the previous saved connection. Temporary profiles must be disconnected separately. Switching can expose traffic outside the VPN. Check NetworkManager after a failed switch.

**Device profiles** lists files kept separately in `~/.local/share/vpnrank/profiles/`. Use directory permissions 700 and file permissions 600. Use a unique client profile per device. VPNRank reads WireGuard client `.conf` files and OpenVPN `.ovpn` files with inline client certificates and keys. OpenSSL reads the certificate expiration date. These files are independent of the saved NetworkManager connections and are never included in a build.

- **Save** makes a private copy. Transfer it securely to its assigned device. Import the file in OpenVPN Connect or WireGuard as appropriate.
- **Show private QR** encodes a WireGuard profile directly on screen using `qrencode`. In the WireGuard phone app, add a tunnel by scanning the code. The QR closes after 60 seconds. It contains the private key. Keep it out of screenshots, chat and screen sharing.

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

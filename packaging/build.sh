#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")/.."
[[ $(uname -m) == x86_64 ]]
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
fetch() {
    local project=$1 asset=$2 digest=$3 target=$4
    if [[ ! -f $target ]]; then
        curl -fSL --retry 3 "https://github.com/AppImage/$project/releases/download/continuous/$asset" -o "$target"
    fi
    echo "$digest  $target" | sha256sum -c -
}
tool=${APPIMAGETOOL:-$work/appimagetool}
runtime=${APPIMAGE_RUNTIME:-$work/runtime}
fetch appimagetool appimagetool-x86_64.AppImage e8c1169c4af66c3184d7ee110713d4be04befe671fa358e2c1591ee840553b03 "$tool"
fetch type2-runtime runtime-x86_64 617aa77314d57c8b8e4fae9c3f0b35af7b30d5529cb69e98f64f92510ed98a46 "$runtime"
chmod +x "$tool"
blood build -o rank
app="$work/VPNRank.AppDir"
lib="$app/usr/lib/vpnrank"
mkdir -p "$lib" "$app/usr/bin" dist
install -m755 packaging/AppRun "$app/AppRun"
printf '%s\n' '#!/bin/sh' 'exec "$(dirname "$0")/../../AppRun" "$@"' > "$app/usr/bin/vpnrank"
chmod +x "$app/usr/bin/vpnrank"
install -m644 local.vpnrank.Desktop.desktop vpnrank.svg "$app/"
rsvg-convert -w 256 -h 256 vpnrank.svg -o "$app/vpnrank.png"
ln -s vpnrank.png "$app/.DirIcon"
install -m644 package.blood updates.py update_ui.py activity.py desktop.py desktop_views.py discovery.py export_dialog.py history.py mobile_profile.py personal.py personal_ui.py monitor.py preflight.py provision.py records.py setup_dialog.py udp.py ui_options.py dashboard.css vpnrank.svg LICENSE "$lib/"
install -m755 rank vpn "$lib/"
out=VPNRank-x86_64.AppImage
ARCH=x86_64 "$tool" --appimage-extract-and-run --runtime-file "$runtime" -n "$app" "$work/$out"
install -m755 "$work/$out" "dist/$out"
(cd dist && sha256sum "$out" > "$out.sha256")

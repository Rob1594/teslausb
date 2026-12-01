#!/bin/bash -eu
#
# Quickly push work-in-progress scripts and web UI files from this checkout
# to a running TeslaUSB, without a full `setup-teslausb upgrade`.
#
# Usage:
#   tools/dev-deploy.sh [-i ssh_key] [--restart] [--dry-run] user@host
#
#   -i KEY      ssh private key to use
#   --restart   restart the archiveloop service afterwards (needed for changes
#               to archiveloop or the archive scripts; an archive in progress
#               is interrupted and resumes on its own)
#   --dry-run   list what would be installed, change nothing
#
# What it installs:
#   run/*, setup/pi/envsetup.sh -> /root/bin/  (only scripts already installed
#                                               there, plus new ones listed below)
#   run/<archive module>/*.sh   -> /root/bin/  (module from ARCHIVE_SYSTEM)
#   teslausb-www/html/*         -> /var/www/html/ (page, styles, cgi-bin)
#
# It never touches the nginx config (setup edits it for the web login), the
# setup scripts' state, or anything outside those folders. For package or
# config changes, still run `setup-teslausb upgrade`.

usage() { sed -n '3,18p' "$0" | sed 's/^# \{0,1\}//'; exit 1; }

ssh_opts=(-o BatchMode=yes -o ConnectTimeout=10)
restart=false
dryrun=false
target=""
while [ $# -gt 0 ]
do
  case "$1" in
    -i) ssh_opts+=(-i "$2"); shift 2 ;;
    --restart) restart=true; shift ;;
    --dry-run) dryrun=true; shift ;;
    -h|--help) usage ;;
    -*) echo "unknown option $1"; usage ;;
    *) target="$1"; shift ;;
  esac
done
[ -n "$target" ] || usage

repo=$(cd "$(dirname "$0")/.." && pwd)

# Scripts that are new in this fork, so they won't exist on a Pi yet.
new_bin_scripts=(wifi-manager teslausb-stats gps-logger sensehat-logger teslausb-tools teslacam-sei)

echo "Checking $target..."
remote_info=$(ssh "${ssh_opts[@]}" "$target" \
  'sudo ls -1 /root/bin; echo "@@ARCHIVE@@"; sudo sed -n "s/^export ARCHIVE_SYSTEM=[\"'"'"']\{0,1\}\([a-z]*\).*/\1/p" /root/teslausb_setup_variables.conf')
installed=$(sed '/@@ARCHIVE@@/,$d' <<< "$remote_info")
archive_system=$(sed -n '/@@ARCHIVE@@/{n;p;}' <<< "$remote_info")
archive_system=${archive_system:-none}

staging=$(mktemp -d)
trap 'rm -rf "$staging"' EXIT
mkdir -p "$staging/root/bin" "$staging/var/www/html"

add_bin() {
  local src="$1" name
  name=$(basename "$src")
  if grep -qx "$name" <<< "$installed" || [[ " ${new_bin_scripts[*]} " == *" $name "* ]]
  then
    cp "$src" "$staging/root/bin/$name"
    chmod 755 "$staging/root/bin/$name"
  fi
}

for f in "$repo"/run/*
do
  [ -f "$f" ] && add_bin "$f"
done
add_bin "$repo/setup/pi/envsetup.sh"
if [ -d "$repo/run/${archive_system}_archive" ]
then
  for f in "$repo/run/${archive_system}_archive"/*.sh
  do
    case "$(basename "$f")" in
      verify-and-configure-archive.sh) ;;  # setup-time only
      *) add_bin "$f" ;;
    esac
  done
fi

(cd "$repo/teslausb-www/html" && tar -cf - --exclude='*.svg' --exclude='*.png' --exclude='*.ico' .) |
  (cd "$staging/var/www/html" && tar -xf -)
chmod 755 "$staging/var/www/html/cgi-bin/"*.sh

echo "Archive module: $archive_system"
echo "Will install:"
(cd "$staging" && find . -type f | sed 's|^\./|  /|' | sort)

if $dryrun
then
  echo "(dry run, nothing changed)"
  exit 0
fi

restart_cmd=true
if $restart
then
  restart_cmd="sudo systemctl restart teslausb && echo 'archiveloop restarted'"
fi

# One connection: make / writable, unpack as root, make it read-only again.
COPYFILE_DISABLE=1 tar -C "$staging" -czf - . | ssh "${ssh_opts[@]}" "$target" "
  set -e
  sudo /root/bin/remountfs_rw > /dev/null
  sudo tar -C / -xzf - --no-same-owner --no-overwrite-dir
  sync
  $restart_cmd
  sudo mount / -o remount,ro 2> /dev/null || echo 'note: / stays writable until the next reboot (busy)'
  echo 'deploy complete'
"

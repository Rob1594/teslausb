#!/bin/bash
# Delete everyday drives (RecentClips day folders) older than KEEP_DAYS from
# the archive. Saved and Sentry events are never touched. The web copy builder
# removes the matching web copies on its next scan.
#   prune-drives.sh ARCHIVE_ROOT [KEEP_DAYS] [--dry-run]
set -eu
root=${1:?archive root, e.g. /mnt/pool/TeslaCam}
keep=${2:-90}
dry=${3:-}
cutoff=$(date -d "$keep days ago" +%Y-%m-%d)
cd "$root"
shopt -s nullglob
for d in RecentClips/20[0-9][0-9]-[0-9][0-9]-[0-9][0-9] \
         EncryptedClips/RecentClips/20[0-9][0-9]-[0-9][0-9]-[0-9][0-9]
do
  [ -d "$d" ] || continue
  day=${d##*/}
  if [[ "$day" < "$cutoff" ]]
  then
    if [ "$dry" = "--dry-run" ]
    then
      echo "would remove $d"
    else
      rm -rf -- "$d"
      echo "removed $d"
    fi
  fi
done

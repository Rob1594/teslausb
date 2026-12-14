#!/bin/bash -eu

function connectionmonitor {
  while true
  do
    for _ in {1..5}
    do
      # archiveloop is checking for, or moving to, a 5 GHz network
      if [ -n "$(find /tmp/wifi_switching -newermt '-120 seconds' 2> /dev/null)" ] ||
         timeout 6 /root/bin/archive-is-reachable.sh "$ARCHIVE_SERVER"
      then
        # sleep and then continue outer loop
        sleep 5
        continue 2
      fi
      sleep 1
    done
    log "connection dead, killing archive-clips"
    # Since there can be a substantial delay before rsync deletes archived
    # source files, give it an opportunity to delete them before killing it
    # hard.
    killall rsync || true
    sleep 2
    killall -9 rsync || true
    kill -9 "$1" || true
    return
  done
}

connectionmonitor $$ &

# Files are copied in place and resumed if interrupted: --partial keeps a
# partially copied file on the archive (e.g. when the car drives off or the Pi
# loses power), and --append-verify continues it from where it stopped on the
# next run, then checksums the whole file. If the check fails, rsync recopies
# that file from scratch. Dashcam files never change once written, so appending
# is safe.
# Older versions copied via a temp dir; remove any leftovers from those.
rsynctmp=".teslausbtmp"
rm -rf "$ARCHIVE_MOUNT/${rsynctmp:?}" || true

rm -f /tmp/archive-rsync-cmd.log /tmp/archive-error.log

while [ -n "${1+x}" ]
do
  if ! (rsync -avhRL --remove-source-files --partial --append-verify --info=progress2 --no-perms --omit-dir-times --stats \
        --log-file=/tmp/archive-rsync-cmd.log --ignore-missing-args \
        --files-from="$2" "$1/" "$ARCHIVE_MOUNT" &> /tmp/rsynclog || [[ "$?" = "24" ]] )
  then
    cat /tmp/archive-rsync-cmd.log /tmp/rsynclog > /tmp/archive-error.log
    exit 1
  fi

  shift 2
done

kill %1 || true

#!/bin/bash

# Live Sense HAT readings (written 10x/second by sensehat-logger). Read-only.
echo "Content-Type: application/json"
echo "Cache-Control: no-store"
echo
cat /tmp/sense_live.json 2> /dev/null || echo '{"running": false}'

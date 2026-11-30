#!/bin/bash

# Satellites in view and their signal strength (written by gps-logger). Read-only.
echo "Content-Type: application/json"
echo "Cache-Control: no-store"
echo
cat /tmp/gps_sats.json 2> /dev/null || echo '{"sats": []}'

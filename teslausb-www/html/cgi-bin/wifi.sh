#!/bin/bash

# Wi-Fi settings for the web UI. All parsing, validation and access checks
# happen in /root/bin/wifi-manager. sudo resets the environment, so the
# request details it needs are passed as arguments; the body goes on stdin.
exec sudo /root/bin/wifi-manager cgi \
  "${REQUEST_METHOD:-GET}" \
  "${REMOTE_USER:-}" \
  "${CONTENT_TYPE:-}" \
  "${HTTP_X_REQUESTED_WITH:-}"

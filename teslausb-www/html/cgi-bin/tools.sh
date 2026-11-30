#!/bin/bash

# Tools tab: status (GET) and maintenance actions (POST, need web login).
exec sudo /root/bin/teslausb-tools cgi "${REQUEST_METHOD:-GET}" "${REMOTE_USER:-}" "${CONTENT_TYPE:-}" "${HTTP_X_REQUESTED_WITH:-}"

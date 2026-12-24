#!/bin/sh
# Entry point of both images: runs the service as the unprivileged user "app".
#
# A container starts as root only so that this script can hand the service its
# data directories. A disk or volume mounted by the platform belongs to root, and
# there is no other moment at which that can be put right. Everything after the
# "exec" has no privileges and no way to get them back.
#
# DATA_DIRS names the environment variables that hold the directories the service
# writes to, so a platform that sets one of them is followed.
set -eu
if [ "$(id -u)" = 0 ]; then
  for name in ${DATA_DIRS}; do
    dir=$(printenv "$name")
    mkdir -p "$dir"
    [ "$(stat -c %U "$dir")" = app ] || chown -R app:app "$dir"
  done
  HOME=/home/app exec setpriv --reuid=app --regid=app --init-groups --no-new-privs "$@"
fi
exec "$@"

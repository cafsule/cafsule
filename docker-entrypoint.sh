#!/bin/sh
set -eu

MEDIA_VOLUME=/data/media

if ! mkdir -p "$MEDIA_VOLUME"; then
    echo "ERROR: Cannot create Railway media volume directory at $MEDIA_VOLUME." >&2
    exit 1
fi

if ! find "$MEDIA_VOLUME" -type d -exec chown 1000:1000 {} + \
    || ! find "$MEDIA_VOLUME" -type d -exec chmod u+rwx {} +; then
    echo "ERROR: Cannot set UID 1000 ownership and write permissions on directories under $MEDIA_VOLUME." >&2
    exit 1
fi

if ! find "$MEDIA_VOLUME" -type d -exec gosu 1000:1000 sh -c \
    'for directory do test -w "$directory" && test -x "$directory" || exit 1; done' \
    sh {} +; then
    echo "ERROR: A directory under $MEDIA_VOLUME is not accessible by UID 1000." >&2
    exit 1
fi

exec gosu 1000:1000 "$@"

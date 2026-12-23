#!/bin/sh
# The DEB's postrm: take away what the prerm made in /opt, told by the folder inside it. rmdir takes away an empty folder and nothing else.
set -eu
if [ "$1" = remove ] && rmdir /opt/.@name@-removal/made-here 2>/dev/null; then
  rmdir /opt/.@name@-removal 2>/dev/null || :
fi

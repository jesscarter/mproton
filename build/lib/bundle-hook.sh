#!/bin/bash
# bundle-hook.sh <bundle>: copy mproton's own files into a bundle that
# mach9's bundle-wine.sh is assembling, just before it signs the tree and
# seals wine.app (build/mach9-patches/0005-bundle-hook.patch). A file added
# after that breaks the seal. MPROTON_STAGE is the directory that holds them,
# laid out like the tree (lib/..., share/...), as build/mproton-build.sh fills it.
set -euo pipefail
bundle=${1:?usage: bundle-hook.sh <bundle>}
: "${MPROTON_STAGE:?}"
tree="$bundle/wine.app/Contents/SharedSupport/wine"
[ -d "$tree/lib/wine" ] || { echo "Error: no Wine tree at $tree" >&2; exit 1; }
# Only below directories the tree has: every top directory needs a link at the
# root of the bundle, which bundle-wine.sh made before this ran.
for d in "$MPROTON_STAGE"/*; do
    [ -d "$tree/${d##*/}" ] || { echo "Error: the Wine tree has no ${d##*/}/" >&2; exit 1; }
done
(cd "$MPROTON_STAGE" && find . -type f | LC_ALL=C sort | sed 's|^\./|    |')
tar -C "$MPROTON_STAGE" -cf - . | tar -C "$tree" -xf -

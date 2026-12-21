#!/usr/bin/env bash
# Usage: linux_release_docker.sh <repo-root> <app_name> <version> <out-dir-name> [sh=1] [deb=1]
#   -> builds the Linux release files (.sh installer, .deb, install helper) into <repo-root>/<out-dir-name>.
# Runs inside a Linux container with Docker, so Windows and macOS hosts (Docker Desktop) build them too.
# Compose project: <app_name>-release (scripts/linux-release.compose.yml). The container is started when it is
# not running; a stopped one is started again, so a run takes seconds. When the build succeeds the container is
# STOPPED, not removed, and the tools it installed stay. A failed build leaves it running so you can look inside:
#   docker compose -p <app_name>-release exec build bash
set -euo pipefail
root="${1:?usage: linux_release_docker.sh <repo-root> <app_name> <version> <out-dir-name> [sh] [deb]}"
name="${2:?app_name}"; ver="${3:?version}"; outdir="${4:?out-dir-name}"
want_sh="${5:-1}"; want_deb="${6:-1}"
compose_file="$(cd "$(dirname "$0")" && pwd)/linux-release.compose.yml"
proj="$name-release"
export MSYS_NO_PATHCONV=1   # Git Bash must not rewrite the container paths below

docker info >/dev/null 2>&1 || { echo "Docker is not running. Start Docker (Docker Desktop on Windows or macOS), then run this again." >&2; exit 1; }
docker compose version >/dev/null 2>&1 || { echo "Docker Compose is missing (the 'docker compose' command). Install Docker Desktop or the compose plugin." >&2; exit 1; }

# The project folder as Docker sees it: a Windows path on Git Bash (mixed form, C:/...), the path itself elsewhere
src="$root"; if command -v cygpath >/dev/null 2>&1; then src="$(cygpath -m "$root")"; fi
export RELEASE_SRC="$src"
# On Linux the files are written by root in the container; give them back to the user who ran the build
if [ "$(uname -s)" = Linux ]; then
  HOST_UID="$(id -u)"; HOST_GID="$(id -g)"; export HOST_UID HOST_GID
fi
dc() { docker compose -p "$proj" -f "$compose_file" "$@"; }

on_fail() { echo "Linux build failed. The container $proj-build-1 is still running so you can look inside: docker compose -p $proj exec build bash" >&2; }
trap on_fail ERR

if [ -n "$(dc ps -q --status running)" ]; then
  echo "Linux build container ($proj) is already running; using it"
else
  dc up -d >/dev/null
  echo "started the Linux build container ($proj)"
fi

# Inside the container: the build tools, PyInstaller for Linux, then the Linux files into the release folder.
dc exec -T \
  -e NAME="$name" -e PKGVER="$ver" -e OUT="/src/$outdir" -e WANT_SH="$want_sh" -e WANT_DEB="$want_deb" \
  -e HOST_UID="${HOST_UID:-}" -e HOST_GID="${HOST_GID:-}" \
  build bash -c '
set -euo pipefail
export DEBIAN_FRONTEND=noninteractive
command -v objdump >/dev/null 2>&1 || { apt-get update -qq >/dev/null && apt-get install -y -qq binutils >/dev/null; }
if [ -f requirements.txt ]; then pip install -q -r requirements.txt pyinstaller; else pip install -q pyinstaller; fi
pyinstaller --noconfirm --distpath build/linux/dist --workpath build/linux/work packaging/app.spec
src=build/linux/dist; [ -d "build/linux/dist/$NAME" ] && src="build/linux/dist/$NAME"
if [ -f build/env/.env.example ]; then cp build/env/.env.example "$src/.env.example"; fi
mkdir -p "$OUT"
if [ "$WANT_SH" = 1 ]; then bash scripts/make_sh.sh "$src" "$OUT/$NAME-$PKGVER-linux.sh" "$NAME"; fi
if [ "$WANT_DEB" = 1 ]; then bash scripts/make_deb.sh "$src" "$NAME" "$PKGVER" "$OUT"; fi
sed "s/^APP=app\$/APP=$NAME/" scripts/install-linux.sh > "$OUT/$NAME-$PKGVER-linux-install.sh"
if [ -n "$HOST_UID" ]; then chown -R "$HOST_UID:$HOST_GID" build/linux "$OUT"; fi
'

dc stop >/dev/null
trap - ERR
echo "Linux release files are in $outdir/. Stopped the container (not removed): the next run starts it in seconds."

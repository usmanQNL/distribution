#!/usr/bin/env bash
# Usage: build_linux_docker.sh <repo-root> <name> <pkgver> <out-dir-name>
# Builds the Linux packages (.deb, .sh and the install script) inside a Linux container, so a
# Windows or macOS machine with Docker can publish them. The container runs as a Docker Compose
# service in the project quelldap-release (override with COMPOSE_PROJECT). It is started when it
# is not already running, and brought down when the build succeeds. A failed build leaves it
# running, so you can look inside with: docker compose -p quelldap-release exec linux-build bash
set -euo pipefail
root="${1:?usage: build_linux_docker.sh <repo-root> <name> <pkgver> <out-dir-name>}"
name="${2:?}"; pkgver="${3:?}"; outdir="${4:?}"
image="${LINUX_BUILD_IMAGE:-python:3.12-slim}"
project="${COMPOSE_PROJECT:-quelldap-release}"
export MSYS_NO_PATHCONV=1   # Git Bash must not rewrite the container paths below
mount="$root"
if command -v cygpath >/dev/null 2>&1; then mount="$(cygpath -w "$root")"; fi   # Docker Desktop wants a Windows path

docker info >/dev/null 2>&1 || { echo "Docker is not running. Start Docker Desktop, then run this again." >&2; exit 1; }
# The compose file lives in build/ (created by release_local.sh); the mount path is passed in as variables
mkdir -p "$root/build"
compose_file="$root/build/linux-build.compose.yml"
cat > "$compose_file" <<'YML'
services:
  linux-build:
    image: ${LINUX_IMAGE}
    working_dir: /src
    volumes:
      - ${LINUX_MOUNT}:/src
    command: sleep infinity
YML
win_file="$mount/build/linux-build.compose.yml"
[ "$mount" = "$root" ] && win_file="$compose_file"
dc() { LINUX_IMAGE="$image" LINUX_MOUNT="$mount" docker compose -p "$project" -f "$win_file" "$@"; }

if [ -z "$(dc ps -q linux-build 2>/dev/null)" ]; then
  dc up -d --wait linux-build >/dev/null 2>&1 || dc up -d linux-build >/dev/null
  echo "started Linux build container in compose project $project ($image)"
else
  echo "Linux build container in compose project $project is already running; using it"
fi

# Inside the container: PyInstaller for Linux, then the two Linux installers into the release folder.
dc exec -T -e NAME="$name" -e PKGVER="$pkgver" -e OUT="$outdir" linux-build bash -c '
set -euo pipefail
apt-get update -qq && apt-get install -y -qq binutils >/dev/null   # PyInstaller on Linux needs objdump
pip install -q -r requirements.txt pyinstaller
pyinstaller --noconfirm --distpath build/linux-dist --workpath build/linux-work packaging/app.spec
src=build/linux-dist; [ -d "build/linux-dist/$NAME" ] && src="build/linux-dist/$NAME"
if [ -f build/env/.env.example ]; then cp build/env/.env.example "$src/.env.example"; fi
bash scripts/make_sh.sh "$src" "$OUT/$NAME-$PKGVER-linux.sh" "$NAME"
bash scripts/make_deb.sh "$src" "$NAME" "$PKGVER" "$OUT"
sed "s/^APP=app\$/APP=$NAME/" scripts/install-linux.sh > "$OUT/$NAME-$PKGVER-linux-install.sh"
'

dc down >/dev/null
echo "Linux packages built in $outdir/; brought down compose project $project"

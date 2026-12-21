#!/usr/bin/env bash
# Usage: build_linux_docker.sh <repo-root> <name> <pkgver> <out-dir-name>
# Builds the Linux packages (.deb, .sh and the install script) inside a Linux container, so a
# Windows or macOS machine with Docker can publish them. The container is started when it is not
# already running, and it is stopped when the build succeeds. A failed build leaves it running,
# so you can look inside with: docker exec -it <name>-linux-build bash
set -euo pipefail
root="${1:?usage: build_linux_docker.sh <repo-root> <name> <pkgver> <out-dir-name>}"
name="${2:?}"; pkgver="${3:?}"; outdir="${4:?}"
image="${LINUX_BUILD_IMAGE:-python:3.12-slim}"
cname="${name}-linux-build"
export MSYS_NO_PATHCONV=1   # Git Bash must not rewrite the container paths below
mount="$root"
if command -v cygpath >/dev/null 2>&1; then mount="$(cygpath -w "$root")"; fi   # Docker Desktop wants a Windows path

docker info >/dev/null 2>&1 || { echo "Docker is not running. Start Docker Desktop, then run this again." >&2; exit 1; }
if [ -z "$(docker ps -q --filter "name=^${cname}\$")" ]; then
  docker rm -f "$cname" >/dev/null 2>&1 || true
  docker run -d --rm --name "$cname" -v "$mount:/src" -w /src "$image" sleep infinity >/dev/null
  echo "started Linux build container $cname ($image)"
else
  echo "Linux build container $cname is already running; using it"
fi

# Inside the container: PyInstaller for Linux, then the two Linux installers into the release folder.
docker exec -e NAME="$name" -e PKGVER="$pkgver" -e OUT="$outdir" "$cname" bash -c '
set -euo pipefail
pip install -q -r requirements.txt pyinstaller
pyinstaller --noconfirm --distpath build/linux-dist --workpath build/linux-work packaging/app.spec
src=build/linux-dist; [ -d "build/linux-dist/$NAME" ] && src="build/linux-dist/$NAME"
if [ -f build/env/.env.example ]; then cp build/env/.env.example "$src/.env.example"; fi
bash scripts/make_sh.sh "$src" "$OUT/$NAME-$PKGVER-linux.sh" "$NAME"
bash scripts/make_deb.sh "$src" "$NAME" "$PKGVER" "$OUT"
sed "s/^APP=app\$/APP=$NAME/" scripts/install-linux.sh > "$OUT/$NAME-$PKGVER-linux-install.sh"
'

docker stop "$cname" >/dev/null
echo "Linux packages built in $outdir/; stopped $cname"

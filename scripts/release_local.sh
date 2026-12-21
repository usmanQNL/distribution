#!/usr/bin/env bash
# Usage: release_local.sh [windows|linux|both]  -> build, checksum, sign and publish on THIS machine (build_location = "local").
# The OS to build: the argument, else local_os in distribution.json, else both.
#   windows: the .exe and installer. Run on a Windows PC only (scripts\release_local.bat); the script stops anywhere else.
#   linux:   the .sh, .deb and install helper, built in a Linux container (scripts/linux_release_docker.sh) on any host with Docker.
# Linux releases also publish <app_name>-<version>-linux-install.sh (installs the .deb or .sh for the user, or system-wide with --system).
# Needs: gh (installed by scripts/ensure_gh.sh if missing, then logged in, or GH_TOKEN set), python3, pyinstaller (for exe/linux binary), zip (node), dpkg-deb (deb), Inno Setup 6 (installer, Windows;
#        installed with winget or choco if missing), cosign (cosign signing) or openssl (ed25519), and gh authenticated with the releases repo, or GH_TOKEN set.
set -euo pipefail
root="$(cd "$(dirname "$0")/.." && pwd)"; cd "$root"

# Which OS releases to build: the argument, else local_os in distribution.json, else both
os_arg="${1:-}"
if [ -z "$os_arg" ]; then os_arg="$(sed -n 's/.*"local_os"[[:space:]]*:[[:space:]]*"\([a-z]*\)".*/\1/p' distribution.json | head -1)"; fi
os_arg="${os_arg:-both}"
case "$os_arg" in windows|linux|both) ;; *) echo "the OS to build must be windows, linux or both (got '$os_arg')" >&2; exit 1 ;; esac
win_on=0; lin_on=0
case "$os_arg" in windows) win_on=1 ;; linux) lin_on=1 ;; both) win_on=1; lin_on=1 ;; esac
host_win=0; case "$(uname -s)" in MINGW*|MSYS*|CYGWIN*) host_win=1 ;; esac
if [ "$win_on" = 1 ] && [ "$host_win" = 0 ]; then
  echo "stopping: Windows releases are built on Windows only, and this machine runs $(uname -s). On a Windows PC, run scripts\\release_local.bat there. To build the Linux release here, run: bash scripts/release_local.sh linux" >&2
  exit 1
fi

# Preflight: git must be installed, and gh must be logged in to the releases repo
if ! command -v git >/dev/null 2>&1; then
  echo "git is not installed. Install it first (see distribution.md, 'Git on the local machine'), then run this again." >&2
  exit 1
fi
# The GitHub CLI publishes the release: find it, or install it (winget/choco, brew, apt/dnf/pacman/zypper)
gh_bin="$(bash scripts/ensure_gh.sh)" || { echo "stopping: the GitHub CLI (gh) is needed to publish the release" >&2; exit 1; }
PATH="$(dirname "$gh_bin"):$PATH"   # a fresh install may not be on this shell's PATH yet
if [ -z "${GH_TOKEN:-}" ] && ! gh auth status --hostname github.com >/dev/null 2>&1; then
  if [ -t 0 ] && [ -t 1 ]; then
    echo "gh is not logged in. Starting: gh auth login (choose GitHub.com, HTTPS, Login with a web browser)" >&2
    gh auth login --hostname github.com --git-protocol https --web && gh auth setup-git \
      || { echo "gh login did not finish. Run: gh auth login (see distribution.md), then run this again." >&2; exit 1; }
  else
    echo "gh is not logged in. Run: gh auth login (see distribution.md), or set GH_TOKEN, then run this again." >&2
    exit 1
  fi
fi
# Python: on Windows the command is often "py" (python3 may be a Store stub that fails). Try each, then the usual folders.
PY="$(command -v python3 2>/dev/null || true)"
if [ -z "$PY" ] || ! "$PY" -c "import sys" >/dev/null 2>&1; then PY="$(command -v python 2>/dev/null || command -v py 2>/dev/null || true)"; fi
if [ -z "$PY" ]; then
  for p in /c/Python3*/python.exe "/c/Users/${USERNAME:-}/AppData/Local/Programs/Python/"Python3*/python.exe "/c/Program Files/Python3"*/python.exe; do
    if [ -f "$p" ]; then PY="$p"; break; fi
  done
fi
if [ -z "$PY" ]; then echo "Python 3 is not found in Git Bash or its usual install folders. Install Python 3 and run this again." >&2; exit 1; fi
cfg() { "$PY" -c "import json,sys;d=json.load(open('distribution.json'));print(eval(sys.argv[1]))" "$1"; }
flag() { [ "$(cfg "d['targets']['$1']")" = "True" ]; }
if [ "$lin_on" = 1 ] && { flag linux_sh || flag linux_deb; }; then
  docker info >/dev/null 2>&1 || { echo "stopping: the Linux packages are built in Docker. Start Docker, then run this again (or build Windows only: scripts/release_local.sh windows)." >&2; exit 1; }
fi
signing="$(cfg "d.get('signing','cosign')")"
releases="${RELEASES_REPO:-$(cfg "d.get('releases_repo','')")}"
bundle_frontend="$(cfg "d.get('bundle_frontend',False)")"
frontend_dir="$(cfg "d.get('frontend_dir') or '.'")"
frontend_dist="$(cfg "d.get('frontend_dist') or 'dist'")"
# Release name: the first part of every release file name (app_name in distribution.json)
name="$(cfg "d.get('app_name') or 'app'")"
[[ "$name" =~ ^[A-Za-z0-9][A-Za-z0-9._-]*$ ]] || { echo "app_name '$name' may use only letters, digits, '.', '_' and '-' (no spaces), starting with a letter or digit" >&2; exit 1; }
major="$(tr -d '[:space:]' < VERSION)"; stamp="$(date -u +%Y%m%d_%H%M)"
ver="v$major.$stamp"              # release tag, same scheme as the workflow
pkgver="$major.${stamp/_/}"       # package version for .deb, .sh and the installer
out="$root/release"; rm -rf "$out"; mkdir -p "$out"
# Ed25519 signing: check RELEASE_SIGNING_KEY now, before the long build (the key text, or a path such as root-private.pem)
if [ "$signing" = ed25519 ]; then
  pubkey=""; [ -f packaging/keys/release-signing-public.pem ] && pubkey=packaging/keys/release-signing-public.pem
  bash scripts/sign.sh - check-key $pubkey || { echo "stopping: set RELEASE_SIGNING_KEY first, for example: export RELEASE_SIGNING_KEY=\"\$HOME/keys/root-private.pem\"" >&2; exit 1; }
fi
# Inno Setup installer: find ISCC now, before the long build, and install Inno Setup 6 if it is missing (Windows only)
iscc=""
if [ "$win_on" = 1 ] && flag windows_inno_installer; then
  case "$(uname -s)" in
    MINGW*|MSYS*|CYGWIN*) iscc="$(bash scripts/ensure_iscc.sh)" || { echo "stopping: the Windows installer is selected but Inno Setup is not available" >&2; exit 1; } ;;
    *) echo "note: the Windows installer is selected, but Inno Setup runs only on Windows; this run skips it. Run scripts\\release_local.bat on Windows for it." >&2 ;;
  esac
fi
if [ "$(cfg "d['targets'].get('docker',False)")" = "True" ]; then
  echo "note: the Docker image is built and pushed to GHCR only by the GitHub workflow; locally, run: docker build -t ${name,,}:$pkgver ." >&2
fi

# 0. Settings template: the project's .env.example, or its .env with every value removed (never the real .env).
#    It goes in the release as <app_name>-<version>-env.example, and next to the program in the installer and Linux packages.
rm -rf build/env
bash scripts/env_example.sh . build/env/.env.example
if [ -f build/env/.env.example ]; then cp build/env/.env.example "$out/$name-$pkgver-env.example"; fi

# 1. Frontend first, so PyInstaller can bundle it (bundle_frontend) and the SPA zip can ship it
if { flag node_spa_zip || [ "$bundle_frontend" = "True" ]; } && [ -f "$frontend_dir/package.json" ]; then
  (cd "$frontend_dir" && npm ci && npm run build)
  if flag node_spa_zip; then
    (cd "$frontend_dir/$frontend_dist" && zip -qr "$out/$name-$pkgver-frontend.zip" .)
  fi
fi

# 2. PyInstaller (only when a packaged target is selected). Output goes to build/dist, apart from the frontend's dist/.
if [ "$win_on" = 1 ] && { flag windows_exe || flag windows_inno_installer; }; then
  pyinstaller --noconfirm --distpath build/dist --workpath build/work packaging/app.spec
  case "$(uname -s)" in
    MINGW*|MSYS*|CYGWIN*) if flag windows_exe; then cp "build/dist/$name.exe" "$out/$name-$pkgver-windows.exe"; fi ;;
  esac
fi

# 3. Linux installers: built in a Linux container from the same project folder (see scripts/linux_release_docker.sh)
if [ "$lin_on" = 1 ] && { flag linux_sh || flag linux_deb; }; then
  sh_on=0; deb_on=0; flag linux_sh && sh_on=1; flag linux_deb && deb_on=1
  bash scripts/linux_release_docker.sh "$root" "$name" "$pkgver" release "$sh_on" "$deb_on"
fi

# 4. Windows Inno Setup (ISCC found or installed in the preflight above; Windows only). It writes straight into release/.
if [ -n "$iscc" ]; then
  # Git Bash rewrites arguments that start with / into paths, which breaks /D; turn that off for ISCC
  # Pass the same defines to every .iss: MyAppName/MyAppVersion (template) and AppName/AppVersion/SourceDir (projects with their own script).
  # ISCC ignores defines a script does not use.
  MSYS_NO_PATHCONV=1 MSYS2_ARG_CONV_EXCL='*' "$iscc" "/DMyAppName=$name" "/DMyAppVersion=$pkgver" \
    "/DAppName=$name" "/DAppVersion=$pkgver" "/DSourceDir=../build/dist" packaging/installer.iss
  # Some scripts write outside release/. Move any new setup .exe into release/.
  for f in out/*setup*.exe ../out/*setup*.exe; do
    [ -f "$f" ] && mv -f "$f" "$out/$name-$pkgver-windows-setup.exe" && break
  done
fi

# 4b. uv deploy bundle: the source at this commit, with scripts/uv-deploy.sh inside
if flag uv_deploy; then
  git archive --format=tar.gz --prefix="$name-$pkgver/" -o "$out/$name-$pkgver-uv.tar.gz" HEAD
fi

# 5. Checksums, then signatures
[ -n "$(find "$out" -maxdepth 1 -type f ! -name '*-env.example' -print -quit)" ] || { echo "nothing selected to build" >&2; exit 1; }
bash scripts/checksums.sh "$out"
case "$signing" in
  cosign) bash scripts/sign.sh "$out" cosign-sums ;;  # one browser sign-in per run
  cosign-all) bash scripts/sign.sh "$out" cosign ;;   # one sign-in per file
  ed25519)
    if [ -f packaging/keys/release-signing-public.pem ]; then
      bash scripts/sign.sh "$out" ed25519 packaging/keys/release-signing-public.pem
    else
      bash scripts/sign.sh "$out" ed25519
    fi ;;
esac

# 6. Publish
[ -n "$releases" ] || { echo "set releases_repo in distribution.json or RELEASES_REPO" >&2; exit 1; }
# Two runs in the same minute would share a tag; keep the second one unique
if gh release view "$ver" --repo "$releases" >/dev/null 2>&1; then ver="$ver.$(date -u +%S)"; fi
notes="$(echo "Released locally from $(git rev-parse --short HEAD 2>/dev/null || echo unknown)"; bash scripts/env_example.sh --notes "$out")"
gh release create "$ver" "$out"/* --repo "$releases" --title "$ver" --notes "$notes"
echo "published $ver to $releases"

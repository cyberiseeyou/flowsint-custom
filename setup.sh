#!/usr/bin/env bash
#
# Flowsint OSINT — Custom Enrichers, Scrapers, Host API & Maltego Transforms
# Setup script: installs and configures everything needed to host and use
# this project on the machine it runs on.
#
#   Designed by CyberISeeYou — https://github.com/cyberiseeyou
#
# Usage:
#   ./setup.sh [options]
#
# Options:
#   --help               Show this help and exit.
#   --yes                Non-interactive: accept defaults, skip confirmations.
#   --skip-docker        Skip Docker / docker compose install and the
#                        Flowsint stack (useful if Docker is already set up).
#   --skip-chrome        Skip Google Chrome install and CDP profile setup.
#   --skip-python        Skip the Python venv and requirements install.
#   --skip-services      Skip systemd user service install (print the
#                        commands instead).
#   --no-systemd         Alias for --skip-services.
#   --data-dir <path>    Base data directory for scraper profiles and
#                        captures (default: ~/.maltego).
#   --profile-dir <path> Chrome profile directory for CDP
#                        (default: ~/.config/chrome-main).
#   --flowsint-dir <path> Where to clone / find upstream Flowsint
#                        (default: ~/Github/flowsint).
#   --install-dir <path> Where this repo's runtime files live
#                        (default: ~/Projects/OSINT_TOOLS/maltego).
#
# The script is idempotent: safe to re-run. It checks before installing
# or creating anything, and never overwrites an existing .env or profile.
#
# Designed by CyberISeeYou — https://github.com/cyberiseeyou

set -u

# ---------------------------------------------------------------------------
# Banner
# ---------------------------------------------------------------------------
cat << 'BANNER'
  ______ _      ______        _______ _____ _   _ _______
 |  ____| |    / __ \ \      / / ____|_   _| \ | |__   __|
 | |__  | |   | |  | \ \    / /| (___   | | |  \| |  | |
 |  __| | |   | |  | |\ \  / /  \___ \  | | | . ` |  | |
 | |    | |___| |__| | \ \/ /   ____) |_| |_| |\  |  | |
 |_|    |______\____/   \__/   |_____/|_____|_| \_|  |_|

   ___   ____ ___ _   _ _____
  / _ \ / ___|_ _| \ | |_   _|
 | | | | |    | ||  \| | | |
 | |_| | |___ | || |\  | | |
  \___/ \____|___|_| \_| |_|

        Custom Enrichers · Scrapers · Host API · Maltego
        Designed by CyberISeeYou — https://github.com/cyberiseeyou
BANNER

# ---------------------------------------------------------------------------
# Defaults (overridable by flags / env)
# ---------------------------------------------------------------------------
SKIP_DOCKER=0
SKIP_CHROME=0
SKIP_PYTHON=0
SKIP_SERVICES=0
ASSUME_YES=0
DATA_DIR="${FLOWSINT_DATA_DIR:-$HOME/.maltego}"
PROFILE_DIR="${CHROME_MAIN_PROFILE:-$HOME/.config/chrome-main}"
FLOWSINT_DIR="${FLOWSINT_DIR:-$HOME/Github/flowsint}"
INSTALL_DIR="${FLOWSINT_INSTALL_DIR:-$HOME/Projects/OSINT_TOOLS/maltego}"
REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PYTHON_BIN="${PYTHON_BIN:-python3}"
VENV_DIR="${VENV_DIR:-$INSTALL_DIR/tps_project/.venv-sdk}"

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------
step()  { echo; echo "==> $*"; }
ok()    { echo "    [ok] $*"; }
note()  { echo "    -- $*"; }
warn()  { echo "    [!] $*" >&2; }
fail()  { echo "    [x] $*" >&2; exit 1; }

usage() {
    sed -n '/^# Usage:/,/^# Designed by/p' "$0" | sed 's/^# \?//'
    echo
    echo "Designed by CyberISeeYou — https://github.com/cyberiseeyou"
}

confirm() {
    # confirm "prompt" — returns 0 on yes. Skipped with --yes.
    if [ "$ASSUME_YES" -eq 1 ]; then return 0; fi
    read -r -p "$1 [y/N] " ans
    case "$ans" in [Yy]*) return 0 ;; *) return 1 ;; esac
}

need_cmd() {
    command -v "$1" >/dev/null 2>&1
}

# ---------------------------------------------------------------------------
# Option parsing
# ---------------------------------------------------------------------------
while [ $# -gt 0 ]; do
    case "$1" in
        --help|-h) usage; exit 0 ;;
        --yes|-y) ASSUME_YES=1 ;;
        --skip-docker) SKIP_DOCKER=1 ;;
        --skip-chrome) SKIP_CHROME=1 ;;
        --skip-python) SKIP_PYTHON=1 ;;
        --skip-services|--no-systemd) SKIP_SERVICES=1 ;;
        --data-dir) DATA_DIR="$2"; shift ;;
        --profile-dir) PROFILE_DIR="$2"; shift ;;
        --flowsint-dir) FLOWSINT_DIR="$2"; shift ;;
        --install-dir) INSTALL_DIR="$2"; VENV_DIR="$INSTALL_DIR/tps_project/.venv-sdk" ;;
        --) shift; break ;;
        *) echo "Unknown option: $1" >&2; usage >&2; exit 2 ;;
    esac
    shift
done

# ---------------------------------------------------------------------------
# Sudo check
# ---------------------------------------------------------------------------
# Privileged steps (apt installs, docker group) need root. The script
# uses sudo for those steps only; the rest runs as the current user.
step "Checking privileges"
if [ "$(id -u)" -eq 0 ]; then
    SUDO=""
    note "running as root"
else
    if need_cmd sudo; then
        SUDO="sudo"
        note "sudo available — privileged steps will use it"
    else
        warn "sudo not found and not running as root."
        warn "Install sudo, or re-run as root, for the apt/docker steps."
        warn "Continuing with unprivileged steps only."
        SUDO="__NO_SUDO__"
    fi
fi

run_priv() {
    # run_priv <cmd...> — runs with sudo if needed, skips if unavailable.
    if [ "$SUDO" = "__NO_SUDO__" ]; then
        warn "skipping privileged step (no sudo): $*"
        return 1
    fi
    if [ -n "$SUDO" ]; then $SUDO "$@"; else "$@"; fi
}

# ---------------------------------------------------------------------------
# 1. System packages
# ---------------------------------------------------------------------------
step "1/7 — System packages"
if need_cmd apt-get; then
    note "apt detected — installing base packages (curl, git, jq, xvfb)"
    run_priv apt-get update -qq \
        && run_priv apt-get install -y -qq curl git jq xvfb \
            python3 python3-venv python3-pip 2>/dev/null \
        && ok "base packages installed" \
        || warn "apt install had an issue — check the output above"
elif need_cmd pacman; then
    note "pacman detected — installing base packages"
    run_priv pacman -Sy --needed --noconfirm curl git jq xorg-server-xvfb python python-pip         && ok "base packages installed"         || warn "pacman install had an issue — install the listed packages manually"
else
    warn "unsupported package manager — install curl, git, jq, Xvfb, Python and pip manually"
fi

# ---------------------------------------------------------------------------
# 2. Google Chrome
# ---------------------------------------------------------------------------
step "2/7 — Google Chrome (CDP browser)"
if [ "$SKIP_CHROME" -eq 1 ]; then
    note "skipped (--skip-chrome)"
else
    if need_cmd google-chrome || need_cmd google-chrome-stable || need_cmd chromium; then
        ok "Chromium-compatible browser already installed"
    elif need_cmd pacman; then
        note "installing Chromium from the Arch repositories"
        run_priv pacman -S --needed --noconfirm chromium             && ok "Chromium installed"             || warn "Chromium install failed — install it manually with pacman"
    elif need_cmd apt-get; then
        note "Chrome not found — installing from Google's apt repo"
        if run_priv apt-get install -y -qq wget gnupg 2>/dev/null; then
            wget -q -O /tmp/google-chrome-key.pub https://dl.google.com/linux/linux_signing_key.pub \
                && run_priv apt-key add /tmp/google-chrome-key.pub 2>/dev/null \
                && echo "deb [arch=amd64] http://dl.google.com/linux/chrome/deb/ stable main" \
                    | run_priv tee /etc/apt/sources.list.d/google-chrome.list >/dev/null \
                && run_priv apt-get update -qq \
                && run_priv apt-get install -y -qq google-chrome-stable \
                && ok "Google Chrome installed" \
                || warn "Chrome install failed — install it manually: https://www.google.com/chrome/"
        else
            warn "could not install Chrome prerequisites — install Chrome manually"
        fi
    else
        warn "install Google Chrome or Chromium manually"
    fi

    # CDP profile: the scraper connects to Chrome via the DevTools port.
    # Chrome 152+ refuses --remote-debugging-port on the DEFAULT profile,
    # so the profile lives at a non-default directory (chrome-main).
    if [ -d "$PROFILE_DIR" ]; then
        ok "Chrome profile exists: $PROFILE_DIR"
    else
        note "creating Chrome profile directory: $PROFILE_DIR"
        mkdir -p "$PROFILE_DIR" && ok "profile dir created"
    fi
    note "To use CDP, launch Chrome with:"
    note "  chromium --user-data-dir=$PROFILE_DIR --remote-debugging-port=9222"
    note "  (or google-chrome-stable with the same arguments)"
    note "Or set the desktop launcher Exec line to that command."
    note "The scraper launches Chrome itself if it is not already running."
fi

# ---------------------------------------------------------------------------
# 3. Data directories
# ---------------------------------------------------------------------------
step "3/7 — Data directories"
for d in \
    "$DATA_DIR/tps" \
    "$DATA_DIR/tps/_tps_profile" \
    "$DATA_DIR/ftn" \
    "$DATA_DIR/ftn/_ftn_profile" \
    "$DATA_DIR/beacon" \
    "$DATA_DIR/beacon/_beacon_profile" \
    "$INSTALL_DIR/tps_project/data/beacon" \
    "$INSTALL_DIR/tps_project/data/mycase" \
    "$INSTALL_DIR/tps_project/data/captures" \
; do
    if [ -d "$d" ]; then
        ok "exists: $d"
    else
        mkdir -p "$d" && ok "created: $d"
    fi
done
chmod 700 "$DATA_DIR" 2>/dev/null || true
note "profiles and captures live under $DATA_DIR (0600/0700 where it matters)"

# ---------------------------------------------------------------------------
# 4. Python venv + requirements
# ---------------------------------------------------------------------------
step "4/7 — Python environment"
if [ "$SKIP_PYTHON" -eq 1 ]; then
    note "skipped (--skip-python)"
else
    if [ ! -d "$VENV_DIR" ]; then
        note "creating venv: $VENV_DIR"
        "$PYTHON_BIN" -m venv "$VENV_DIR" \
            && ok "venv created" \
            || fail "could not create venv — install python3-venv"
    else
        ok "venv exists: $VENV_DIR"
    fi
    # shellcheck disable=SC1091
    # Install the SDK + scraper requirements into the venv.
    if [ -f "$REPO_DIR/maltego/requirements-sdk.txt" ]; then
        note "installing requirements-sdk.txt"
        "$VENV_DIR/bin/pip" install -q -r "$REPO_DIR/maltego/requirements-sdk.txt" \
            && ok "SDK requirements installed" \
            || warn "pip install had an issue — see output above"
    else
        warn "requirements-sdk.txt not found in $REPO_DIR/maltego/"
    fi
    # Playwright (for CDP connections) + scrapling fetchers need a browser.
    # The scrapers use the SYSTEM Chrome, not Playwright's bundled one,
    # so no `playwright install` download is required.
    if "$VENV_DIR/bin/python" -c "import playwright" 2>/dev/null; then
        ok "playwright available in venv"
    else
        note "installing playwright into the venv"
        "$VENV_DIR/bin/pip" install -q playwright \
            && ok "playwright installed" \
            || warn "playwright install failed — CDP will not work without it"
    fi
    # scrapling fetchers (StealthyFetcher fallback path)
    "$VENV_DIR/bin/python" -c "import scrapling.fetchers" 2>/dev/null \
        && ok "scrapling fetchers available" \
        || warn "scrapling fetchers not importable — check requirements-sdk.txt"
fi

# ---------------------------------------------------------------------------
# 5. Docker + Flowsint stack
# ---------------------------------------------------------------------------
step "5/7 — Docker and the Flowsint stack"
if [ "$SKIP_DOCKER" -eq 1 ]; then
    note "skipped (--skip-docker)"
else
    if ! need_cmd docker; then
        note "Docker not found — installing from docker.com"
        if curl -fsSL https://get.docker.com -o /tmp/get-docker.sh; then
            run_priv sh /tmp/get-docker.sh \
                && ok "Docker installed" \
                || warn "Docker install failed — install it manually: https://docs.docker.com/engine/install/"
        else
            warn "could not download the Docker install script"
        fi
    else
        ok "Docker already installed: $(docker --version)"
    fi
    if ! docker compose version >/dev/null 2>&1; then
        warn "docker compose (v2 plugin) not found — install Docker Desktop or the compose plugin"
    else
        ok "docker compose available: $(docker compose version --short)"
    fi
    # Add the user to the docker group so compose works without sudo.
    if [ -n "$SUDO" ] && [ "$SUDO" != "__NO_SUDO__" ] && [ "$(id -u)" -ne 0 ]; then
        if id -nG "$USER" | grep -qw docker; then
            ok "user $USER is in the docker group"
        else
            run_priv usermod -aG docker "$USER" \
                && note "added $USER to the docker group — log out/in for it to take effect" \
                || warn "could not add $USER to the docker group"
        fi
    fi

    # Upstream Flowsint checkout.
    if [ -d "$FLOWSINT_DIR/.git" ]; then
        ok "upstream Flowsint already cloned: $FLOWSINT_DIR"
    else
        note "cloning upstream Flowsint to $FLOWSINT_DIR"
        mkdir -p "$(dirname "$FLOWSINT_DIR")"
        git clone https://github.com/reconurge/flowsint.git "$FLOWSINT_DIR" \
            && ok "Flowsint cloned" \
            || warn "clone failed — check network access to github.com"
    fi

    # .env — generate secrets if missing, never overwrite.
    if [ -d "$FLOWSINT_DIR" ]; then
        if [ -f "$FLOWSINT_DIR/.env" ]; then
            ok ".env exists — leaving it alone"
        else
            note "generating $FLOWSINT_DIR/.env with random secrets"
            AUTH_SECRET="$(openssl rand -hex 32 2>/dev/null || head -c 32 /dev/urandom | od -An -tx1 | tr -d ' \n')"
            VAULT_KEY="$(openssl rand -hex 32 2>/dev/null || head -c 32 /dev/urandom | od -An -tx1 | tr -d ' \n')"
            {
                echo "# Generated by flowsint-osint setup.sh — DO NOT COMMIT"
                echo "AUTH_SECRET=$AUTH_SECRET"
                echo "MASTER_VAULT_KEY_V1=$VAULT_KEY"
                echo "NEO4J_USERNAME=neo4j"
                echo "NEO4J_PASSWORD=$(openssl rand -hex 16 2>/dev/null || echo changeme-neo4j)"
                echo "POSTGRES_USER=flowsint"
                echo "POSTGRES_PASSWORD=$(openssl rand -hex 16 2>/dev/null || echo changeme-postgres)"
                echo "POSTGRES_DB=flowsint"
                echo "LLM_PROVIDER=openai"
                echo "LLM_MODEL=qwen3.5:9b"
                echo "OPENAI_API_KEY=flm-local"
                echo "OPENAI_BASE_URL=http://host.docker.internal:52625/v1"
            } > "$FLOWSINT_DIR/.env"
            chmod 600 "$FLOWSINT_DIR/.env"
            ok ".env generated (600)"
        fi
        # Compose requires the host API token when it parses the override,
        # so provision it before any optional "docker compose up" prompt.
        HOST_API_CONFIG_DIR="$HOME/.config/flowsint-osint"
        HOST_API_ENV="$HOST_API_CONFIG_DIR/host-api.env"
        mkdir -p "$HOST_API_CONFIG_DIR"
        chmod 700 "$HOST_API_CONFIG_DIR"
        if [ ! -s "$HOST_API_ENV" ] || ! grep -q '^TPS_HOST_API_TOKEN=' "$HOST_API_ENV"; then
            EARLY_HOST_API_TOKEN="$("$PYTHON_BIN" -c 'import secrets; print(secrets.token_urlsafe(48))')"
            printf 'TPS_HOST_API_TOKEN=%s\n' "$EARLY_HOST_API_TOKEN" > "$HOST_API_ENV"
            chmod 600 "$HOST_API_ENV"
        else
            EARLY_HOST_API_TOKEN="$(sed -n 's/^TPS_HOST_API_TOKEN=//p' "$HOST_API_ENV" | tail -n1)"
        fi
        if [ -n "$EARLY_HOST_API_TOKEN" ]; then
            if grep -q '^TPS_HOST_API_TOKEN=' "$FLOWSINT_DIR/.env"; then
                sed -i "s|^TPS_HOST_API_TOKEN=.*|TPS_HOST_API_TOKEN=$EARLY_HOST_API_TOKEN|" "$FLOWSINT_DIR/.env"
            else
                printf '\n# Shared token for the local OSINT host API\nTPS_HOST_API_TOKEN=%s\n' "$EARLY_HOST_API_TOKEN" >> "$FLOWSINT_DIR/.env"
            fi
            chmod 600 "$FLOWSINT_DIR/.env"
        fi
        # Apply the custom compose override.
        if [ -f "$REPO_DIR/docker/docker-compose.override.yml" ]; then
            cp "$REPO_DIR/docker/docker-compose.override.yml" \
                "$FLOWSINT_DIR/docker-compose.override.yml" \
                && ok "compose override applied to $FLOWSINT_DIR"
        fi
        # Copy the custom enrichers into the Flowsint tree.
        if [ -d "$REPO_DIR/enrichers" ]; then
            note "installing custom enrichers into the Flowsint tree"
            ENR_BASE="$FLOWSINT_DIR/flowsint-enrichers/src/flowsint_enrichers"
            for group in individual phone email location username courtcase document; do
                for f in "$REPO_DIR/enrichers/$group"/*.py; do
                    [ -f "$f" ] || continue
                    base="$(basename "$f")"
                    # enrichers/individual/individual_to_tps.py -> individual/to_tps.py
                    short="to_${base#*_to_}"
                    # handle the flm_summary special case
                    case "$base" in
                        individual_to_flm_summary.py) short="to_flm.py" ;;
                    esac
                    mkdir -p "$ENR_BASE/$group"
                    cp "$f" "$ENR_BASE/$group/$short"
                done
            done
            for helper in host_api_client.py osint_policy.py osint_common.py report_builder.py partial_identifiers.py; do
                if [ -f "$REPO_DIR/enrichers/$helper" ]; then
                    cp "$REPO_DIR/enrichers/$helper" "$ENR_BASE/$helper"
                    ok "enrichers/$helper"
                fi
            done
            ok "custom enrichers installed"
            note "restart the api/celery containers to pick them up:"
            note "  cd $FLOWSINT_DIR && docker compose -f docker-compose.dev.yml -f docker-compose.override.yml up -d"
        fi
        # Warn when the Flowsint checkout is not at the pinned upstream
        # commit: patch files are full-file copies from that revision.
        if [ -f "$REPO_DIR/UPSTREAM_PIN" ] && [ -d "$FLOWSINT_DIR/.git" ]; then
            PIN_COMMIT="$(sed -n 's/^UPSTREAM_COMMIT=//p' "$REPO_DIR/UPSTREAM_PIN" | tail -n1)"
            if [ -n "$PIN_COMMIT" ]; then
                if (cd "$FLOWSINT_DIR" && git merge-base --is-ancestor "$PIN_COMMIT" HEAD 2>/dev/null); then
                    ok "Flowsint checkout contains pinned upstream $PIN_COMMIT"
                else
                    warn "Flowsint checkout does not contain pinned upstream commit $PIN_COMMIT — patches may not apply cleanly"
                fi
            fi
        fi
        # Apply the Advanced Collections patches. The files under
        # docker/patches/collections/ mirror upstream paths, so each
        # one is copied straight over the matching file in the
        # Flowsint tree (new files are created, upstream files are
        # replaced). Includes the api Dockerfile reload fix.
        if [ -d "$REPO_DIR/docker/patches/collections" ]; then
            note "applying Advanced Collections patches to the Flowsint tree"
            (cd "$REPO_DIR/docker/patches/collections" && find . -type f | while read -r f; do
                mkdir -p "$FLOWSINT_DIR/$(dirname "$f")"
                cp "$f" "$FLOWSINT_DIR/$f"
            done)
            PATCH_COUNT="$(find "$REPO_DIR/docker/patches/collections" -type f | wc -l | tr -d ' ')"
            ok "Advanced Collections patches applied ($PATCH_COUNT files)"
            # Remove upstream files our patches deleted (copy-over
            # alone cannot express deletions). Paths are relative
            # to the Flowsint checkout root; blank lines and
            # comments are skipped.
            DELETIONS_FILE="$REPO_DIR/docker/patches/collections-deletions.txt"
            if [ -f "$DELETIONS_FILE" ]; then
                DELETED_COUNT=0
                while IFS= read -r rel || [ -n "$rel" ]; do
                    case "$rel" in ''|'#'*) continue ;; esac
                    if [ -f "$FLOWSINT_DIR/$rel" ]; then
                        rm -f "$FLOWSINT_DIR/$rel"
                        DELETED_COUNT=$((DELETED_COUNT + 1))
                    fi
                done < "$DELETIONS_FILE"
                ok "patch deletions applied ($DELETED_COUNT files removed)"
            fi
            note "Collections needs an api rebuild and the DB migration:"
            note "  cd $FLOWSINT_DIR && docker compose -f docker-compose.dev.yml -f docker-compose.override.yml up -d --build api celery app"
            note "  docker compose -f docker-compose.dev.yml -f docker-compose.override.yml exec api alembic upgrade head"
        fi
        # Start the stack (only with confirmation unless --yes).
        if confirm "Start the Flowsint dev stack now? (docker compose up -d)"; then
            (cd "$FLOWSINT_DIR" && docker compose -f docker-compose.dev.yml -f docker-compose.override.yml up -d) \
                && ok "Flowsint stack is up — UI at http://localhost:5173" \
                || warn "docker compose up failed — see output above"
        else
            note "skipped starting the stack. Start it later with:"
            note "  cd $FLOWSINT_DIR && docker compose -f docker-compose.dev.yml -f docker-compose.override.yml up -d"
        fi
    fi
fi

# ---------------------------------------------------------------------------
# 6. Install the runtime files (scrapers, host API, Maltego)
# ---------------------------------------------------------------------------
step "6/7 — Installing runtime files"
mkdir -p "$INSTALL_DIR/tps_project"
# Single installation manifest: every runtime file the host API, scrapers,
# and Maltego server need, as "repo-relative:install-relative" pairs. The
# copy loop and the final verification both read this list, so a file can
# never be installed without being verified (or vice versa).
RUNTIME_MANIFEST="
scrapers/tps.py:tps.py
scrapers/ftn.py:ftn.py
scrapers/beacon.py:beacon.py
scrapers/chrome_cdp.py:chrome_cdp.py
scrapers/mycase_docs.py:mycase_docs.py
scrapers/mlpl.py:mlpl.py
scrapers/warmup_tps.py:warmup_tps.py
scrapers/beacon_tool.py:beacon_tool.py
scrapers/name_variants.py:name_variants.py
scrapers/entity_resolution.py:entity_resolution.py
scrapers/partial_identifiers.py:partial_identifiers.py
scrapers/person_verification.py:person_verification.py
scrapers/findagrave.py:findagrave.py
scrapers/obituary_parser.py:obituary_parser.py
scrapers/phone_tools.py:phone_tools.py
scrapers/behindtheemail.py:behindtheemail.py
scrapers/zehef.py:zehef.py
scrapers/whatsmyname.py:whatsmyname.py
scrapers/thatsthem.py:thatsthem.py
scrapers/photo_collector.py:photo_collector.py
scrapers/anywho.py:anywho.py
scrapers/idcrawl.py:idcrawl.py
scrapers/nuwber.py:nuwber.py
scrapers/deepfind.py:deepfind.py
scrapers/social_profiles.py:social_profiles.py
scrapers/legacy.py:legacy.py
scrapers/github_emails.py:github_emails.py
scrapers/email_permutations.py:email_permutations.py
scrapers/xposedornot.py:xposedornot.py
scrapers/hibp.py:hibp.py
scrapers/socialscan.py:socialscan.py
scrapers/dork_runner.py:dork_runner.py
scrapers/records_directory.py:records_directory.py
scrapers/reverse_image.py:reverse_image.py
scrapers/exif_tools.py:exif_tools.py
scrapers/tools/inject_tps_cookies.py:tools/inject_tps_cookies.py
scrapers/tools/inject_beacon_cookies.py:tools/inject_beacon_cookies.py
scrapers/tools/refresh_beacon_cookies_from_har.py:tools/refresh_beacon_cookies_from_har.py
host-api/tps_host_api.py:tps_host_api.py
maltego/sdk_transforms.py:sdk_transforms.py
maltego/llm.py:llm.py
maltego/project.py:project.py
maltego/settings.py:settings.py
maltego/extensions.py:extensions.py
maltego/flowsint_entities.py:flowsint_entities.py
maltego/sdk_server.py:sdk_server.py
"
MANIFEST_MISSING=0
for entry in $RUNTIME_MANIFEST; do
    src="${entry%%:*}"
    dest="${entry##*:}"
    if [ -f "$REPO_DIR/$src" ]; then
        mkdir -p "$INSTALL_DIR/tps_project/$(dirname "$dest")"
        cp "$REPO_DIR/$src" "$INSTALL_DIR/tps_project/$dest" && ok "$src"
    else
        warn "required runtime file missing from repo: $src"
        MANIFEST_MISSING=1
    fi
done
if [ "$MANIFEST_MISSING" -ne 0 ]; then
    warn "installation is incomplete — fix the missing files above and re-run"
fi
ok "runtime files installed to $INSTALL_DIR/tps_project"
note "the host API listens on :8000, the Maltego server on :3000 (loopback HTTPS)"

# ---------------------------------------------------------------------------
# Host API authentication secret (shared by systemd and Docker Compose)
# ---------------------------------------------------------------------------
step "Provisioning host API authentication"
HOST_API_CONFIG_DIR="$HOME/.config/flowsint-osint"
HOST_API_ENV="$HOST_API_CONFIG_DIR/host-api.env"
mkdir -p "$HOST_API_CONFIG_DIR"
chmod 700 "$HOST_API_CONFIG_DIR"
if [ ! -s "$HOST_API_ENV" ] || ! grep -q '^TPS_HOST_API_TOKEN=' "$HOST_API_ENV"; then
    HOST_API_TOKEN="$("$PYTHON_BIN" -c 'import secrets; print(secrets.token_urlsafe(48))')"
    printf 'TPS_HOST_API_TOKEN=%s\n' "$HOST_API_TOKEN" > "$HOST_API_ENV"
    chmod 600 "$HOST_API_ENV"
    ok "generated host API bearer token"
else
    HOST_API_TOKEN="$(sed -n 's/^TPS_HOST_API_TOKEN=//p' "$HOST_API_ENV" | tail -n1)"
    note "reusing existing host API token"
fi
if [ -n "$HOST_API_TOKEN" ]; then
    # Keep runtime paths configurable and aligned with installer options.
    for pair in \
        "FLOWSINT_ENV=$FLOWSINT_DIR/.env" \
        "CHROME_MAIN_PROFILE=$PROFILE_DIR" \
        "FTN_PROFILE_DIR=$DATA_DIR/ftn/_ftn_profile" \
        "BEACON_PROFILE_DIR=$DATA_DIR/beacon/_beacon_profile" \
        "BEACON_MEDIA_DIR=$INSTALL_DIR/tps_project/data/beacon"; do
        key="${pair%%=*}"
        value="${pair#*=}"
        if grep -q "^${key}=" "$HOST_API_ENV"; then
            sed -i "s|^${key}=.*|${key}=${value}|" "$HOST_API_ENV"
        else
            printf '%s\n' "$pair" >> "$HOST_API_ENV"
        fi
    done
    if ! grep -q '^FLOWSINT_SERVICE_SUBJECT=' "$HOST_API_ENV"; then
        printf 'FLOWSINT_SERVICE_SUBJECT=osint-service@cybermc.tech\n' >> "$HOST_API_ENV"
        note "FLOWSINT_SERVICE_SUBJECT defaulted to osint-service@cybermc.tech — create that account in Flowsint and grant it access to your investigations (merge resolution runs as this account)"
    fi
    chmod 600 "$HOST_API_ENV"
fi
if [ -n "$HOST_API_TOKEN" ] && [ -d "$FLOWSINT_DIR" ]; then
    FLOWSINT_ENV_FILE="$FLOWSINT_DIR/.env"
    touch "$FLOWSINT_ENV_FILE"
    if grep -q '^TPS_HOST_API_TOKEN=' "$FLOWSINT_ENV_FILE"; then
        sed -i "s|^TPS_HOST_API_TOKEN=.*|TPS_HOST_API_TOKEN=$HOST_API_TOKEN|" "$FLOWSINT_ENV_FILE"
    else
        printf '\n# Shared token for the local OSINT host API\nTPS_HOST_API_TOKEN=%s\n' "$HOST_API_TOKEN" >> "$FLOWSINT_ENV_FILE"
    fi
    chmod 600 "$FLOWSINT_ENV_FILE"
    ok "configured Docker Compose host API token"
fi

# ---------------------------------------------------------------------------
# 7. Systemd user services
# ---------------------------------------------------------------------------
step "7/7 — Systemd user services"
install_service() {
    # install_service <src> <name>
    local src="$1" name="$2"
    local dest="$HOME/.config/systemd/user/$name"
    mkdir -p "$HOME/.config/systemd/user"
    if [ -f "$src" ]; then
        cp "$src" "$dest"
        # Keep the host API unit aligned with --install-dir rather than
        # assuming the historical default runtime directory.
        if [ "$name" = "tps-host-api.service" ]; then
            sed -i "s|%h/Projects/OSINT_TOOLS/maltego|$INSTALL_DIR|g" "$dest"
        fi
        ok "installed $name"
    else
        warn "service source not found: $src"
    fi
}
if [ "$SKIP_SERVICES" -eq 1 ]; then
    note "skipped (--skip-services). To install manually:"
    note "  cp host-api/tps-host-api.service ~/.config/systemd/user/"
    note "  cp maltego/maltego-tps.service ~/.config/systemd/user/"
    note "  systemctl --user daemon-reload"
    note "  systemctl --user enable --now tps-host-api.service maltego-tps.service"
else
    install_service "$REPO_DIR/host-api/tps-host-api.service" "tps-host-api.service"
    install_service "$REPO_DIR/maltego/maltego-tps.service" "maltego-tps.service"
    if [ -f "$REPO_DIR/docker/flm.service" ]; then
        install_service "$REPO_DIR/docker/flm.service" "flm.service"
    fi
    systemctl --user daemon-reload 2>/dev/null \
        && ok "systemd user units reloaded" \
        || warn "systemctl --user daemon-reload failed (no user systemd?)"
    if confirm "Enable and start the services now? (tps-host-api, maltego-tps)"; then
        systemctl --user enable --now tps-host-api.service maltego-tps.service 2>/dev/null \
            && ok "services started" \
            || warn "could not start services — check 'systemctl --user status tps-host-api'"
    else
        note "start them later with:"
        note "  systemctl --user enable --now tps-host-api.service maltego-tps.service"
    fi
    # linger so user services survive logout (needed for the host API).
    if need_cmd loginctl; then
        run_priv loginctl enable-linger "$USER" 2>/dev/null \
            && ok "linger enabled for $USER" \
            || note "linger not enabled (may already be on, or needs root)"
    fi
fi

# ---------------------------------------------------------------------------
# Verification — fail loudly if any runtime file is missing
# ---------------------------------------------------------------------------
step "Verifying installed runtime files"
MISSING=0
if [ -n "${ENR_BASE:-}" ] && [ -d "$ENR_BASE" ]; then
    for f in osint_common.py osint_policy.py host_api_client.py report_builder.py partial_identifiers.py; do
        if [ ! -f "$ENR_BASE/$f" ]; then
            warn "missing enricher helper: $ENR_BASE/$f"
            MISSING=1
        fi
    done
else
    warn "enricher package directory not found — helpers not verified"
    MISSING=1
fi
# Verification reads the same manifest as the copy loop.
for entry in $RUNTIME_MANIFEST; do
    dest="${entry##*:}"
    if [ ! -f "$INSTALL_DIR/tps_project/$dest" ]; then
        warn "missing runtime file: $INSTALL_DIR/tps_project/$dest"
        MISSING=1
    fi
done
if [ "$MISSING" -eq 0 ]; then
    ok "all runtime files present"
else
    warn "installation is incomplete — see warnings above"
fi

# ---------------------------------------------------------------------------
# Done
# ---------------------------------------------------------------------------
echo
echo "==============================================================="
echo "  Flowsint OSINT setup complete."
echo
echo "  Flowsint UI:   http://localhost:5173"
echo "  Flowsint API:  http://localhost:5001/api"
echo "  Neo4j:         http://localhost:7474"
echo "  Host API:      http://localhost:8000  (POST /trigger-tps, ...)"
echo "  FLM (LLM):     http://localhost:52625/v1"
echo "  Maltego seed:  https://127.0.0.1:3000/seed"
echo
echo "  Next steps:"
echo "    1. Open Chrome with the CDP flag (or let a scraper launch it):"
echo "         google-chrome-stable --user-data-dir=$PROFILE_DIR --remote-debugging-port=9222"
echo "    2. Visit a protected source (TruePeopleSearch, Beacon) once in"
echo "       that Chrome so its session cookies are established."
echo "    3. Open the Flowsint UI, create an investigation, add a node,"
echo "       and run an enricher."
echo
echo "  Designed by CyberISeeYou — https://github.com/cyberiseeyou"
echo "==============================================================="

#!/usr/bin/env bash
# setup-test-env.sh - OS-aware, optimized setup for the Media Lake test suites.
#
# Prepares (and optimizes) everything the `make test` target needs to run. That
# target executes three independent suites, each with its own toolchain:
#
#   1. infra/                  -> uv run --extra dev python -m pytest tests/
#      plus a second invocation for constructs/data/opensearch/provisioner/tests
#      (the provisioner imports its siblings flat, so it cannot share a process
#      with tests/ — see the testpaths comment in infra/pyproject.toml)
#   2. frontend/               -> pnpm run test:run         (Vitest)
#   3. backend/src/shared-node -> pnpm test                 (Vitest, pnpm workspace)
#
# The stock `make install` only covers infra + frontend, so a fresh machine fails
# on the shared-node suite. This script closes that gap and tunes installs to the
# host: it detects macOS vs Amazon Linux vs a generic Linux server and customizes
# the system package manager, Node/pnpm provisioning, and concurrency accordingly.
#
# Usage:
#   scripts/setup-test-env.sh [options]
#
# Options:
#   --check         Verify the environment is test-ready. Installs nothing; exits
#                   non-zero if any suite is not ready.
#   --skip-system   Do not attempt to install system prerequisites (node, jq, ...).
#                   Only install project-level dependencies.
#   --with-hooks    Also install pre-commit hooks (off by default; not needed for tests).
#   --frozen        Force reproducible installs (pnpm --frozen-lockfile, pip from lock).
#                   Auto-enabled when CI=true.
#   -h, --help      Show this help.
#
# Exit codes: 0 = success / ready, 1 = setup or readiness check failed.

set -euo pipefail

# --------------------------------------------------------------------------- #
# Resolve repo root from this script's location so it works from any CWD.
# --------------------------------------------------------------------------- #
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"
cd "$REPO_ROOT"

# --------------------------------------------------------------------------- #
# Output helpers (color only when attached to a TTY).
# --------------------------------------------------------------------------- #
if [ -t 1 ]; then
    RED=$'\033[0;31m'; GREEN=$'\033[0;32m'; YELLOW=$'\033[1;33m'
    BLUE=$'\033[0;34m'; BOLD=$'\033[1m'; NC=$'\033[0m'
else
    RED=''; GREEN=''; YELLOW=''; BLUE=''; BOLD=''; NC=''
fi

log()   { printf '%s\n' "$*"; }
info()  { printf '%s==>%s %s\n' "$BLUE" "$NC" "$*"; }
ok()    { printf '%s[ok]%s %s\n' "$GREEN" "$NC" "$*"; }
warn()  { printf '%s[warn]%s %s\n' "$YELLOW" "$NC" "$*"; }
err()   { printf '%s[fail]%s %s\n' "$RED" "$NC" "$*" >&2; }
step()  { printf '\n%s%s%s\n' "$BOLD" "$*" "$NC"; }

# --------------------------------------------------------------------------- #
# Argument parsing.
# --------------------------------------------------------------------------- #
MODE="install"        # install | check
SKIP_SYSTEM=0
WITH_HOOKS=0
FROZEN=0
[ "${CI:-}" = "true" ] && FROZEN=1

while [ $# -gt 0 ]; do
    case "$1" in
        --check)        MODE="check" ;;
        --skip-system)  SKIP_SYSTEM=1 ;;
        --with-hooks)   WITH_HOOKS=1 ;;
        --frozen)       FROZEN=1 ;;
        -h|--help)
            sed -n '2,40p' "$0" | sed 's/^# \{0,1\}//'
            exit 0
            ;;
        *) err "Unknown option: $1"; exit 1 ;;
    esac
    shift
done

# --------------------------------------------------------------------------- #
# OS / architecture / CPU detection.
#
# OS_FAMILY is one of: macos | amazon-linux | linux | unknown
# Amazon Linux is distinguished from other distros because its package manager
# (dnf on AL2023, yum on AL2) and default repos differ from Debian/Ubuntu hosts.
# --------------------------------------------------------------------------- #
OS_FAMILY="unknown"
OS_PRETTY="unknown"
PKG_MGR=""
CORES=4

detect_os() {
    local kernel
    kernel="$(uname -s)"
    case "$kernel" in
        Darwin)
            OS_FAMILY="macos"
            OS_PRETTY="macOS $(sw_vers -productVersion 2>/dev/null || true) ($(uname -m))"
            PKG_MGR="brew"
            ;;
        Linux)
            local id="" id_like="" pretty=""
            if [ -r /etc/os-release ]; then
                # shellcheck disable=SC1091
                . /etc/os-release
                id="${ID:-}"; id_like="${ID_LIKE:-}"; pretty="${PRETTY_NAME:-}"
            fi
            # Amazon Linux reports ID=amzn; older AMIs only have /etc/system-release.
            if printf '%s %s' "$id" "$id_like" | grep -qiE 'amzn|amazon'; then
                OS_FAMILY="amazon-linux"
            elif [ -r /etc/system-release ] && grep -qi 'amazon linux' /etc/system-release; then
                OS_FAMILY="amazon-linux"
                pretty="$(cat /etc/system-release)"
            else
                OS_FAMILY="linux"
            fi
            OS_PRETTY="${pretty:-Linux} ($(uname -m))"
            PKG_MGR="$(detect_linux_pkg_mgr)"
            ;;
        *)
            OS_FAMILY="unknown"
            OS_PRETTY="$kernel ($(uname -m))"
            ;;
    esac
}

detect_linux_pkg_mgr() {
    # Prefer dnf (AL2023, Fedora) over yum (AL2, CentOS); fall back to Debian/others.
    for m in dnf yum apt-get zypper pacman; do
        if command -v "$m" >/dev/null 2>&1; then
            printf '%s' "$m"
            return 0
        fi
    done
    printf ''
}

detect_cores() {
    if command -v nproc >/dev/null 2>&1; then
        CORES="$(nproc)"
    elif [ "$OS_FAMILY" = "macos" ]; then
        CORES="$(sysctl -n hw.ncpu 2>/dev/null || echo 4)"
    else
        CORES="$(getconf _NPROCESSORS_ONLN 2>/dev/null || echo 4)"
    fi
    # Guard against empty / zero values.
    case "$CORES" in ''|*[!0-9]*) CORES=4 ;; esac
    [ "$CORES" -lt 1 ] && CORES=4
    return 0   # never let a false test above become the function's exit status (set -e)
}

# Run a privileged command: direct when root, via sudo otherwise.
SUDO=""
maybe_set_sudo() {
    if [ "$(id -u)" -ne 0 ]; then
        if command -v sudo >/dev/null 2>&1; then
            SUDO="sudo"
        else
            SUDO=""   # no sudo available; privileged installs will be skipped
        fi
    fi
}

# Privileged stdin runner for `curl ... | <installer>` pipelines that must run
# as root and preserve the environment. A bare "$SUDO -E bash -" breaks when
# already root: $SUDO is empty, so the line collapses to "-E bash -" and the
# shell tries to exec "-E" (=> "-E: command not found", exit 127). Branch on the
# effective uid instead: run bash directly as root, or via "sudo -E" otherwise.
priv_bash() {
    if [ "$(id -u)" -eq 0 ]; then
        bash -
    elif [ -n "$SUDO" ]; then
        sudo -E bash -
    else
        # No elevation available; run unprivileged and let the caller detect the
        # resulting failure rather than emitting a broken command.
        bash -
    fi
}

# --------------------------------------------------------------------------- #
# System package installation (best-effort, OS-specific).
# --------------------------------------------------------------------------- #
pkg_install() {
    # $@ = package names (must match the active package manager's naming)
    case "$OS_FAMILY" in
        macos)
            command -v brew >/dev/null 2>&1 || { warn "Homebrew not found; skipping '$*'"; return 1; }
            brew install "$@"
            ;;
        amazon-linux|linux)
            if [ -z "$PKG_MGR" ]; then warn "No supported package manager; skipping '$*'"; return 1; fi
            if [ -z "$SUDO" ] && [ "$(id -u)" -ne 0 ]; then
                warn "sudo unavailable; cannot install '$*' system-wide"
                return 1
            fi
            case "$PKG_MGR" in
                dnf)     $SUDO dnf install -y "$@" ;;
                yum)     $SUDO yum install -y "$@" ;;
                apt-get) $SUDO apt-get update -y && $SUDO apt-get install -y "$@" ;;
                zypper)  $SUDO zypper install -y "$@" ;;
                pacman)  $SUDO pacman -S --noconfirm "$@" ;;
                *) warn "Unsupported package manager '$PKG_MGR'"; return 1 ;;
            esac
            ;;
        *) warn "Unknown OS; cannot auto-install '$*'"; return 1 ;;
    esac
}

ensure_jq() {
    command -v jq >/dev/null 2>&1 && return 0
    info "Installing jq (used by Makefile SSM cache helpers)..."
    pkg_install jq || warn "Could not install jq automatically."
}

ensure_python() {
    if command -v python3 >/dev/null 2>&1; then return 0; fi
    info "python3 not found; attempting install..."
    case "$OS_FAMILY" in
        macos)        pkg_install python@3.13 || true ;;
        amazon-linux) pkg_install python3 python3-pip || true ;;
        linux)
            case "$PKG_MGR" in
                apt-get) pkg_install python3 python3-pip python3-venv || true ;;
                *)       pkg_install python3 python3-pip || true ;;
            esac
            ;;
    esac
    command -v python3 >/dev/null 2>&1 || { err "python3 is required but could not be installed automatically."; exit 1; }
}

# uv is REQUIRED, not an optimization. The infra environment is built from
# infra/uv.lock (`uv sync`), and every infra Python tool runs through
# `uv run --extra dev` so the dev extra is always present — see the Makefile.
# Before this, CI installed with pip and the extra came along by luck of the
# `.[dev]` syntax; a bare `uv run` silently omitted it, which is how the
# OpenSearch provisioner suite spent its whole life failing collection.
#
# INSTALL LOCATION MATTERS. This script runs as a subshell of `make test-setup`,
# so an `export PATH` here does NOT reach the caller — `make test` would still
# get "uv: not found" (it did, on the first CI run of this change). So install
# into a directory that is ALREADY on PATH when we can write one, and only fall
# back to ~/.local/bin otherwise, telling the user what to add.
#
# The official installer needs no root and behaves identically on macOS, Amazon
# Linux and generic Linux, so unlike Node this needs no per-OS branch.
ensure_uv() {
    if command -v uv >/dev/null 2>&1; then
        info "uv present: $(uv --version)"
        return 0
    fi

    # Pick a target that the calling shell will already find. In a CI container
    # we are root and /usr/local/bin is on PATH; on a dev machine it usually is
    # not writable, so ~/.local/bin is the fallback.
    local target=""
    for candidate in /usr/local/bin "$HOME/.local/bin"; do
        if [ -d "$candidate" ] && [ -w "$candidate" ]; then target="$candidate"; break; fi
    done
    [ -z "$target" ] && target="$HOME/.local/bin"

    info "Installing uv into $target (required: the infra env is built from infra/uv.lock)..."
    if command -v curl >/dev/null 2>&1; then
        curl -LsSf https://astral.sh/uv/install.sh | env UV_INSTALL_DIR="$target" sh >/dev/null 2>&1 || true
    elif command -v wget >/dev/null 2>&1; then
        wget -qO- https://astral.sh/uv/install.sh | env UV_INSTALL_DIR="$target" sh >/dev/null 2>&1 || true
    fi

    export PATH="$target:$PATH"
    if ! command -v uv >/dev/null 2>&1; then
        err "uv is required but could not be installed automatically."
        err "Install it manually: https://docs.astral.sh/uv/getting-started/installation/"
        exit 1
    fi
    ok "uv installed: $(uv --version)  [$target]"

    # `export` above dies with this subshell. If uv landed somewhere the caller
    # cannot see, say so plainly rather than letting `make test` fail with a bare
    # "uv: not found".
    case ":$PATH_AT_ENTRY:" in
        *":$target:"*) ;;
        *) warn "$target is not on your PATH. Add it before running make test:"
           warn "  export PATH=\"$target:\$PATH\"" ;;
    esac
}

# Provision Node to match .nvmrc (major 24). Strategy differs per OS because
# distro repos rarely ship a current Node; NodeSource is the portable route.
ensure_node() {
    local want_major
    want_major="$(tr -dc '0-9' < "$REPO_ROOT/.nvmrc" 2>/dev/null || echo 24)"
    [ -z "$want_major" ] && want_major=24

    if command -v node >/dev/null 2>&1; then
        local have_major
        have_major="$(node -p 'process.versions.node.split(".")[0]' 2>/dev/null || echo 0)"
        if [ "$have_major" -ge "$want_major" ] 2>/dev/null; then
            return 0
        fi
        warn "Node $have_major found but >= $want_major required (.nvmrc)."
    else
        info "Node.js not found; attempting install (target major $want_major)..."
    fi

    # Prefer an already-present version manager (no sudo, respects .nvmrc).
    if [ -s "${NVM_DIR:-$HOME/.nvm}/nvm.sh" ]; then
        # shellcheck disable=SC1090
        . "${NVM_DIR:-$HOME/.nvm}/nvm.sh"
        nvm install "$want_major" && nvm use "$want_major" && return 0
    fi

    case "$OS_FAMILY" in
        macos)
            pkg_install "node@${want_major}" || pkg_install node || true
            ;;
        amazon-linux|linux)
            # NodeSource provides current majors for both rpm and deb families.
            # Pipe the setup script through priv_bash (not "$SUDO -E bash -"),
            # which works whether we're already root (CI containers) or need sudo.
            if [ -n "$SUDO" ] || [ "$(id -u)" -eq 0 ]; then
                if [ "$PKG_MGR" = "apt-get" ]; then
                    curl -fsSL "https://deb.nodesource.com/setup_${want_major}.x" | priv_bash && \
                        pkg_install nodejs || true
                else
                    curl -fsSL "https://rpm.nodesource.com/setup_${want_major}.x" | priv_bash && \
                        pkg_install nodejs || true
                fi
            else
                warn "Cannot install Node without sudo. Install Node $want_major manually or use nvm."
            fi
            ;;
    esac
    command -v node >/dev/null 2>&1 || { err "Node.js is required but could not be installed automatically."; exit 1; }
}

# Ensure pnpm exists. Prefer an existing binary; otherwise provision via corepack
# (bundled with Node >= 16) which is the portable, cross-OS mechanism.
ensure_pnpm() {
    if command -v pnpm >/dev/null 2>&1; then return 0; fi
    info "pnpm not found; provisioning via corepack..."
    if command -v corepack >/dev/null 2>&1; then
        corepack enable >/dev/null 2>&1 || true
        # shared-node pins pnpm@10 via packageManager; activate a matching line.
        corepack prepare pnpm@10.0.0 --activate >/dev/null 2>&1 || corepack prepare pnpm@latest --activate >/dev/null 2>&1 || true
    fi
    if ! command -v pnpm >/dev/null 2>&1; then
        case "$OS_FAMILY" in
            macos) pkg_install pnpm || true ;;
            *)     npm install -g pnpm >/dev/null 2>&1 || $SUDO npm install -g pnpm >/dev/null 2>&1 || true ;;
        esac
    fi
    command -v pnpm >/dev/null 2>&1 || { err "pnpm is required but could not be installed automatically."; exit 1; }
}

# --------------------------------------------------------------------------- #
# Project dependency installation (the part that actually unblocks the tests).
# --------------------------------------------------------------------------- #
NET_CC=16          # pnpm network concurrency; tuned to cores below
# The caller's PATH, captured before we prepend anything, so ensure_uv can tell
# whether an install landed somewhere `make test` will actually find.
PATH_AT_ENTRY="$PATH"

compute_tuning() {
    # Network concurrency scales with cores but is capped to avoid thrashing.
    NET_CC=$(( CORES * 2 ))
    [ "$NET_CC" -lt 8 ] && NET_CC=8
    [ "$NET_CC" -gt 32 ] && NET_CC=32
    # Explicit: the cap test above is the last command, and a false test returns
    # 1, which `set -e` treats as this function failing.
    return 0
}

install_infra_python() {
    step "Python deps: infra/ (pytest, moto, hypothesis, ruff, opensearch-py, ...)"
    export PIP_DISABLE_PIP_VERSION_CHECK=1
    (
        cd "$REPO_ROOT/infra"
        # `uv sync` builds infra/.venv to exactly match infra/uv.lock, and
        # --extra dev pulls in the test/lint toolchain. This replaced
        # `pip install -e ".[dev]"`: pip resolved at install time, so CI could
        # get a different set than the lock pins, and nothing verified the two
        # agreed. --frozen (CI) fails if the lock is stale rather than quietly
        # re-resolving.
        #
        # infra/.venv is also where the Makefile's deploy helpers already look
        # for an interpreter, so this feeds them too.
        if [ "$FROZEN" = "1" ]; then
            info "uv sync --extra dev --frozen (reproducible: lockfile is authoritative)"
            uv sync --extra dev --frozen
        else
            info "uv sync --extra dev"
            uv sync --extra dev
        fi
    )
    ok "infra Python dependencies ready"
}

install_frontend() {
    step "Node deps: frontend/ (Vitest, React, ...)"
    local flags="--prefer-offline --network-concurrency=$NET_CC"
    [ "$FROZEN" = "1" ] && flags="$flags --frozen-lockfile"
    (
        cd "$REPO_ROOT/frontend"
        # shellcheck disable=SC2086
        pnpm install $flags
    )
    ok "frontend dependencies ready"
}

ensure_deploy_config() {
    step "Config: infra/deploy-config.yaml (required by the CDK config manager)"

    local target="$REPO_ROOT/infra/deploy-config.yaml"
    local example="$REPO_ROOT/infra/deploy-config.example.yaml"

    if [ -f "$target" ]; then
        ok "deploy-config.yaml present"
        return 0
    fi

    # The infra suite builds real stacks through ConfigManager, which reads
    # `infra/deploy-config.yaml` at a hardcoded path. That file is gitignored (it
    # carries an account-specific admin email), so a fresh clone has none and the
    # loader raises SourceNotFoundError — 554 errors and 213 failures out of 2398
    # tests, all from one missing file.
    #
    # CI gets the tracked example copied in. A developer does NOT: silently
    # writing example deployment values into a working tree invites deploying
    # them, and `make deploy-configure` exists to produce a real one.
    if [ "${CI:-}" = "true" ]; then
        if [ ! -f "$example" ]; then
            err "Neither deploy-config.yaml nor deploy-config.example.yaml exists; the infra suite cannot run."
            exit 1
        fi
        cp "$example" "$target"
        ok "deploy-config.yaml created from the tracked example (CI only)"
        warn "Values are placeholders — valid for synth and tests, NOT for deployment."
    else
        warn "infra/deploy-config.yaml is missing; the infra suite will error with SourceNotFoundError."
        warn "Create a real one with:  make deploy-configure"
        warn "Or, just to run the tests:  cp infra/deploy-config.example.yaml infra/deploy-config.yaml"
    fi
}

install_shared_node() {
    step "Node deps: backend/src/shared-node/ (pnpm workspace: utilities, opensearch-client, neptune-client, data-access)"
    local flags="--prefer-offline --network-concurrency=$NET_CC"
    [ "$FROZEN" = "1" ] && flags="$flags --frozen-lockfile"
    (
        cd "$REPO_ROOT/backend/src/shared-node"
        # A single install at the workspace root provisions all member packages.
        # shellcheck disable=SC2086
        pnpm install $flags
    )
    ok "shared-node workspace dependencies ready"
}

install_hooks() {
    step "pre-commit hooks"
    # The hooks build their Python environments with python3.13
    # (default_language_version in .pre-commit-config.yaml).
    if ! command -v python3.13 >/dev/null 2>&1 && command -v uv >/dev/null 2>&1; then
        uv python install 3.13 || warn "could not install python3.13 with uv"
    fi
    if command -v pre-commit >/dev/null 2>&1; then
        pre-commit install
        pre-commit install --hook-type commit-msg
        pre-commit install --hook-type pre-push
        ok "pre-commit hooks installed"
    else
        warn "pre-commit not installed; skipping (run: make install-hooks, which pins the CI version)"
    fi
}

# --------------------------------------------------------------------------- #
# Readiness check (--check): verify, install nothing.
# --------------------------------------------------------------------------- #
run_check() {
    local failures=0

    step "Test environment readiness check"
    log "OS:        $OS_PRETTY  [$OS_FAMILY]"
    log "Cores:     $CORES"
    log ""

    check_cmd() {
        # $1=binary $2=required(1/0) $3=version-cmd
        if command -v "$1" >/dev/null 2>&1; then
            ok "$1 -> $(eval "$3" 2>&1 | head -n1)"
        else
            if [ "$2" = "1" ]; then err "$1 missing (required)"; failures=$((failures+1));
            else warn "$1 missing (optional)"; fi
        fi
    }

    check_cmd node    1 'node --version'
    check_cmd pnpm    1 'pnpm --version'
    check_cmd python3 1 'python3 --version'
    check_cmd jq      0 'jq --version'
    check_cmd uv      1 'uv --version'

    log ""
    # Suite 1: the infra env can run pytest AND import the dev-extra packages the
    # suite needs. Checking pytest alone was not enough — it is what let the
    # OpenSearch provisioner suite look "permanently broken" while the
    # environment reported itself ready. opensearchpy is the canary: it comes
    # only from the dev extra, so if it imports, the extra is really installed.
    if (cd "$REPO_ROOT/infra" && uv run --extra dev python -m pytest --version >/dev/null 2>&1); then
        ok "infra: pytest available (via uv run --extra dev)"
    else
        err "infra: pytest not available (run setup without --check)"; failures=$((failures+1))
    fi
    if (cd "$REPO_ROOT/infra" && uv run --extra dev python -c 'import opensearchpy' >/dev/null 2>&1); then
        ok "infra: dev extra installed (opensearchpy imports)"
    else
        err "infra: dev extra missing — the OpenSearch provisioner suite cannot run"; failures=$((failures+1))
    fi

    # Suite 2: frontend deps + vitest present
    if [ -d "$REPO_ROOT/frontend/node_modules/vitest" ]; then
        ok "frontend: node_modules + vitest present"
    else
        err "frontend: dependencies not installed"; failures=$((failures+1))
    fi

    # Suite 3: shared-node workspace deps installed. pnpm hoists into the
    # workspace-root node_modules/.pnpm store, so that is the reliable marker.
    if [ -d "$REPO_ROOT/backend/src/shared-node/node_modules/.pnpm" ] || \
       [ -d "$REPO_ROOT/backend/src/shared-node/utilities/node_modules" ]; then
        ok "shared-node: workspace dependencies present"
    else
        err "shared-node: workspace dependencies not installed"; failures=$((failures+1))
    fi

    log ""
    if [ "$failures" -eq 0 ]; then
        ok "Environment is test-ready. Run: make test"
        return 0
    fi
    err "$failures issue(s) found. Run: make test-setup"
    return 1
}

# --------------------------------------------------------------------------- #
# Main.
# --------------------------------------------------------------------------- #
main() {
    detect_os
    detect_cores
    maybe_set_sudo
    compute_tuning

    if [ "$MODE" = "check" ]; then
        run_check
        return $?
    fi

    step "Media Lake test environment setup"
    log "OS:           $OS_PRETTY  [$OS_FAMILY]"
    log "Pkg manager:  ${PKG_MGR:-n/a}"
    log "Cores:        $CORES"
    log "pnpm net cc:  $NET_CC"
    log "Python env:   infra/.venv via uv sync --extra dev"
    log "Frozen mode:  $([ "$FROZEN" = 1 ] && echo yes || echo no)"

    if [ "$SKIP_SYSTEM" -eq 0 ]; then
        step "System prerequisites ($OS_FAMILY)"
        ensure_python
        ensure_uv
        ensure_node
        ensure_pnpm
        ensure_jq
    else
        warn "Skipping system prerequisite checks (--skip-system)"
        # uv is not optional even when skipping system installs: nothing in the
        # infra suite can run without it.
        command -v uv >/dev/null 2>&1 || ensure_uv
    fi

    install_infra_python
    ensure_deploy_config
    install_frontend
    install_shared_node

    [ "$WITH_HOOKS" -eq 1 ] && install_hooks

    step "Done"
    ok "All three test suites are provisioned for $OS_FAMILY."
    log ""
    log "Next steps:"
    log "  make test            # run everything"
    log "  make test-infra      # Python / CDK only"
    log "  make test-frontend   # frontend Vitest only"
    log "  make test-node       # shared-node workspace only"
    log "  make test-setup-check # re-verify readiness"
}

main "$@"

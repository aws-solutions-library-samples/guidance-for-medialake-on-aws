# Media Lake Makefile
# Common commands for development and deployment

.PHONY: install dev test test-core test-consumers test-deploy-validation test-scope test-contracts post-deploy-check deploy-completeness-check test-setup test-setup-check lint format build deploy deploy-configure resolve-config validate-config network-discover deploy-auth deploy-ui destroy diff synth clean clear-ssm-cache help hooks install-hooks check-hooks setup setup-frontend-env setup-env-dev setup-env-staging setup-env-prod deploy-clean deploy-agents agents-live-check venv

# AWS Profile support - use PROFILE=<name>, profile=<name> or AWS_PROFILE=<name>
# Example: make deploy PROFILE=<profile>  (or profile=<profile>, AWS_PROFILE=<profile>)
# AWS_PROFILE is forwarded as an explicit --profile on purpose: when static
# AWS_ACCESS_KEY_ID credentials are also in the environment, boto3 and the CLI
# use those and ignore AWS_PROFILE, so a target read a different account.
PROFILE ?=
profile ?=
_PROFILE := $(or $(PROFILE),$(profile),$(AWS_PROFILE))
AWS_PROFILE_FLAG := $(if $(_PROFILE),--profile $(_PROFILE),)

# Interpreter choice shared by the workstation scripts: the infra virtualenv's
# Python when it exists (it has boto3 and can import infra/constants), else
# system python3. This is the same choice post-deploy-check makes inline.
PY ?= $(if $(wildcard infra/.venv/bin/python),infra/.venv/bin/python,python3)

# cdk.json runs the app as `python3 infra/app.py`, so `python3` must be an interpreter
# with infra/requirements.txt installed. An activated virtualenv wins; otherwise
# infra/.venv (from `make venv` or `uv sync`) is put first on PATH for every target.
ifeq ($(VIRTUAL_ENV),)
ifneq ($(wildcard infra/.venv/bin/python),)
export PATH := $(CURDIR)/infra/.venv/bin:$(PATH)
endif
endif

# The deploy Region. Nothing ties the test deployment's profile Region to the deploy Region,
# so deploy-clean, deploy-agents and agents-live-check require it and refuse any
# AWS call without it. It is optional on post-deploy-check (see that target).
REGION ?=

# Default target
help:
	@echo "Media Lake - Available Commands"
	@echo ""
	@echo "  make setup             - Full development setup (deps + hooks)"
	@echo "  make venv              - Install the CDK app's Python dependencies into infra/.venv (pip)"
	@echo "  make install           - Install all dependencies (Python + Node.js)"
	@echo "  make hooks             - Use the repository git hooks where present; once per clone"
	@echo "  make install-hooks     - Install the optional pre-commit framework hooks"
	@echo "  make check-hooks       - Verify pre-commit hooks are installed"
	@echo "  make dev               - Setup env + start frontend development server"
	@echo "  make setup-frontend-env - Setup frontend .env from AWS SSM (dev environment)"
	@echo "  make setup-env-dev     - Setup frontend .env for dev environment"
	@echo "  make setup-env-staging - Setup frontend .env for staging environment"
	@echo "  make setup-env-prod    - Setup frontend .env for prod environment"
	@echo "  make test              - FULL gate (~15m). Major boundaries only: epic/phase done,"
	@echo "                           codebase switch, contract change, pre-CR, pre-deploy"
	@echo "  make test-scope        - Run ONLY the suites your current changes touch (~seconds-1m)"
	@echo "                           This is the per-story command. SINCE=main for branch scope,"
	@echo "                           LIST=1 to print the plan, LINT=1 to lint changed files too"
	@echo "  make test-contracts    - Run contracts consumer conformance suites (all consumers)"
	@echo ""
	@echo "  Visual regression + QA specs:"
	@echo "  make visual-seed       - Seed the deterministic corpus (idempotent)"
	@echo "  make visual-pull       - Sync approved baselines down from S3"
	@echo "  make visual            - Run the visual suite against a deployed env"
	@echo "  make visual-a11y-gate  - Node settings panel a11y gate (fails on findings)"
	@echo "  make visual-update     - Re-record baselines (review before approving)"
	@echo "  make visual-status      - Baselines on disk vs approved, + last approval"
	@echo "  make visual-sheet      - Reviewable HTML contact sheet (SHARE=1 for a link, INLINE=1 for one file)"
	@echo "  make qa-validate       - Lint the qa/specs intent library (no target needed)"
	@echo "  make qa-validate-ci    - Same, but fails on an unparseable spec (what CI runs)"
	@echo "  make qa-plan           - Emit agent execution packets (QA_ARGS=\"--feature connectors\")"
	@echo ""
	@echo "  make test-nodes        - Run pipeline node suites (NODES=\"map-items\" to narrow)"
	@echo "  make test-layers       - Run Lambda layer suites"
	@echo "  make test-setup        - OS-aware optimized setup of everything 'make test' needs"
	@echo "                           (detects macOS / Amazon Linux / Linux). Options:"
	@echo "                           SKIP_SYSTEM=1 WITH_HOOKS=1 FROZEN=1"
	@echo "  make test-setup-check  - Verify the environment is test-ready (installs nothing)"
	@echo "  make lint              - Run linters (ruff + eslint + node)"
	@echo "  make format            - Format code (ruff + prettier)"
	@echo "  make build             - Build the project"
	@echo "  make deploy-configure  - Interactive wizard: create infra/deploy-config.yaml"
	@echo "  make validate-config   - Check a config and the target account before deploying"
	@echo "                           Options: CONFIG=<file> ENV=<env> PROFILE=<name> OFFLINE=1"
	@echo "  make network-discover  - Find VPC and subnet ids for network.existing_vpc"
	@echo "                           Options: VPC=<vpc-id> REGION=<region> PROFILE=<name>"
	@echo "  make resolve-config    - Overlay an S3 deploy config (it wins) into"
	@echo "                           infra/deploy-config.effective.yaml"
	@echo "                           Options: EXTERNAL=s3://<bucket>/<key> VERSION=<id> ENV=<env>"
	@echo "                           DRY_RUN=1 ALLOW_PREFIX_CHANGE=1 PROFILE=<name>"
	@echo "  make deploy            - Deploy CDK infrastructure"
	@echo "                           EXTERNAL_CONFIG=s3://<bucket>/<key> overlays it first"
	@echo "  make destroy           - Destroy CDK infrastructure (clears SSM cache)"
	@echo "  make diff              - Show CDK diff"
	@echo "  make synth             - Synthesize CloudFormation templates"
	@echo "  make clean             - Clean build artifacts"
	@echo "  make clear-ssm-cache   - Clear cached SSM parameters from cdk.context.json"
	@echo "  make fetch-aws-exports - Download aws-exports.json from deployed UI bucket"
	@echo "                           Usage: make fetch-aws-exports ENV=dev"
	@echo ""
	@echo "  AWS Profile: Add PROFILE=<name> to any AWS/CDK command"
	@echo "               Example: make deploy PROFILE=<profile>"
	@echo ""

# =============================================================================
# PRE-COMMIT HOOKS
# =============================================================================

# Enable the repository's git hooks. Where the repository carries .githooks/ (the
# maintainers' secret scan and documentation hook), point core.hooksPath at it;
# otherwise use the pre-commit framework (make install-hooks).
hooks:
	@if [ -d .githooks ]; then \
		git config core.hooksPath .githooks; \
		echo "✓ core.hooksPath = .githooks (secret scan + documentation hook run on every commit)"; \
	else \
		echo "No .githooks/ in this checkout; run 'make install-hooks' for the pre-commit hooks."; \
	fi

# The pre-commit release the hooks run under. Keep in step with PRE_COMMIT_VERSION in
# .gitlab-ci.yml (the `lint:hooks` job), so a hook behaves the same here and in CI.
PRE_COMMIT_VERSION ?= 4.7.0

# Install pre-commit hooks (all stages)
install-hooks:
	@echo "Installing pre-commit hooks..."
	@# python3.13 on PATH for the hook environments (default_language_version in
	@# .pre-commit-config.yaml). uv puts the executable in ~/.local/bin.
	@uv python install 3.13 --quiet
	@pip install "pre-commit==$(PRE_COMMIT_VERSION)" --quiet
	@pre-commit install
	@pre-commit install --hook-type commit-msg
	@pre-commit install --hook-type pre-push
	@echo "✓ Pre-commit hooks installed"
# `core.hooksPath`, when it is set, OVERRIDES .git/hooks,
# which is where the three commands above write. When it is set, they are
# INERT — git never looks at the files they create. Say so rather than
# printing a checkmark for something that will not run.
	@HP=$$(git config --get core.hooksPath); \
	if [ -n "$$HP" ]; then \
		echo ""; \
		echo "⚠ core.hooksPath is set to '$$HP', which overrides .git/hooks —"; \
		echo "  the hooks just installed will NOT fire on commit or push."; \
		echo "  That is the intended setup here: $$HP/pre-commit runs"; \
		echo "  the secret scan and the documentation hook only, deliberately, so"; \
		echo "  commits are never blocked by formatting or lint hooks."; \
		echo ""; \
		echo "  Run the framework explicitly instead:"; \
		echo "    pre-commit run --files <paths>      # what you changed (fast)"; \
		echo "    pre-commit run --all-files          # whole tree"; \
		echo "    pre-commit run --hook-stage pre-push --all-files"; \
		echo "    make lint                           # the full CI-equivalent check"; \
	fi

# Verify hooks are installed
check-hooks:
# Report the state that actually decides whether hooks run. Checking only for
# .git/hooks/pre-commit reported success for hooks that core.hooksPath makes
# unreachable — a green message for a gate that was not there.
	@HP=$$(git config --get core.hooksPath); \
	if [ -d .githooks ] && [ "$$HP" != ".githooks" ]; then \
		echo "⚠ core.hooksPath is '$$HP', not .githooks: the documentation hook will not run."; \
		echo "  Fix with 'make hooks'."; \
		exit 1; \
	fi; \
	if [ -n "$$HP" ]; then \
		echo "ℹ core.hooksPath = '$$HP' — the pre-commit framework is MANUAL in"; \
		echo "  this repo by design (secret scan + documentation hook run on commit)."; \
		echo "  Use: pre-commit run --files <paths>, or 'make lint' for the full check."; \
		exit 0; \
	fi; \
	if [ ! -f .git/hooks/pre-commit ]; then \
		echo "⚠ Pre-commit hooks not installed. Run 'make install-hooks'"; \
		exit 1; \
	fi; \
	MISSING=""; \
	for h in commit-msg pre-push; do \
		[ -f ".git/hooks/$$h" ] || MISSING="$$MISSING $$h"; \
	done; \
	if [ -n "$$MISSING" ]; then \
		echo "⚠ Installed, but missing hook type(s):$$MISSING"; \
		echo "  The pre-push tier (whole-program typecheck, cdk-nag, test suites)"; \
		echo "  will not run. Fix with 'make install-hooks'."; \
		exit 1; \
	fi; \
	echo "✓ Pre-commit hooks are installed (pre-commit, commit-msg, pre-push)"

# Full development setup (dependencies + hooks)
setup: install install-hooks hooks
	@echo ""
	@echo "✅ Development environment ready!"
	@echo ""
	@echo "Quick reference:"
	@echo "  - Start dev server: make dev"
	@echo "  - Run all hooks: pre-commit run --all-files"
	@echo "  - Bypass hooks (emergency): git commit --no-verify"
	@echo ""

# =============================================================================
# DEPENDENCIES
# =============================================================================

# The CDK app's runtime dependencies in infra/.venv, for deploying without uv.
# Developers get the same venv (plus the dev extra) from `make install`.
venv:
	@if [ ! -x infra/.venv/bin/python ]; then python3 -m venv infra/.venv; fi
	infra/.venv/bin/python -m pip install --upgrade --quiet pip
	infra/.venv/bin/python -m pip install --quiet -r infra/requirements.txt
	@echo "✓ infra/.venv ready. make targets use it automatically; or: source infra/.venv/bin/activate"

# Install all dependencies with parallel optimizations
install:
	@echo "Installing Python dependencies..."
	cd infra && uv sync --extra dev
	@echo "Installing Node.js dependencies with parallelization..."
	cd frontend && pnpm install --network-concurrency=16 --prefer-offline
	@echo "Done!"

# =============================================================================
# DEVELOPMENT ENVIRONMENT
# =============================================================================

# Start frontend development server with automatic environment setup
dev: setup-frontend-env
	@echo "Starting development environment..."
	@cd frontend && pnpm install && pnpm dev

# Setup frontend environment variables from AWS SSM (default: dev)
setup-frontend-env:
	@echo "Setting up frontend environment..."
	@bash scripts/setup-frontend-env.sh dev $(_PROFILE)

# Setup for specific environment
setup-env-dev:
	@echo "Setting up environment for dev..."
	@bash scripts/setup-frontend-env.sh dev $(_PROFILE)

setup-env-staging:
	@echo "Setting up environment for staging..."
	@bash scripts/setup-frontend-env.sh staging $(_PROFILE)

setup-env-prod:
	@echo "Setting up environment for prod..."
	@bash scripts/setup-frontend-env.sh prod $(_PROFILE)

# Set up (and optimize) everything the `test` target needs to run.
# OS-aware: detects macOS vs Amazon Linux vs generic Linux and tunes the system
# package manager, Node/pnpm provisioning, and install concurrency to the host.
# Unlike `make install`, this also installs the backend/src/shared-node pnpm
# workspace that `make test` exercises.
#
# Optional flags (pass as VAR=1):
#   SKIP_SYSTEM=1  - skip system prerequisite installs (node, jq, ...); deps only
#   WITH_HOOKS=1   - also install pre-commit hooks
#   FROZEN=1       - reproducible installs (frozen lockfiles); auto-on when CI=true
test-setup:
	@bash scripts/setup-test-env.sh \
		$(if $(filter 1,$(SKIP_SYSTEM)),--skip-system,) \
		$(if $(filter 1,$(WITH_HOOKS)),--with-hooks,) \
		$(if $(filter 1,$(FROZEN)),--frozen,)

# Verify the environment is test-ready without installing anything.
test-setup-check:
	@bash scripts/setup-test-env.sh --check

# Run all tests. The full gate, unchanged in content: the existing per-area targets
# below, in this order. CI runs the same targets as parallel jobs — `test` runs
# test-core; test:frontend, test:layers and test:extensions run the rest — so the
# local command and the pipeline cannot drift apart.
test: test-infra test-layers test-nodes test-agent-runtime test-frontend test-node test-consumers test-deploy-validation

# The CI `test` job's share: infra + provisioner, shared-node, contract consumers,
# and the offline unit tests of the deploy-validation harness.
test-core: test-infra test-node test-consumers test-deploy-validation

# Offline unit tests of the collections-redesign live harness (~1s, no AWS).
test-deploy-validation:
	cd deploy-validation/collections-redesign && uv run --no-project --python 3.13 \
		--with 'pytest>=8' --with boto3 --with websockets \
		python -m pytest tests -q -rs -p no:cacheprovider

# Contracts change-control for what changed (test-contracts runs every consumer).
test-consumers:
	bash contracts/scripts/validate-consumers.sh

# Contracts change-control: run every registered consumer's conformance suite
# regardless of whether contracts changed (see contracts/consumers.json).
test-contracts:
	bash contracts/scripts/validate-consumers.sh --all

# =============================================================================
# VISUAL REGRESSION + QA INTENT SPECS
# =============================================================================
#
# Two halves of one regression story, deliberately split by what each can answer:
#
#   Visual (Playwright + pixel baselines)  "did it CHANGE?"  deterministic, gateable
#   QA specs (agent + browser)             "is it RIGHT?"    judgement, advisory
#
# Baselines are NEVER in git — they live in a shared S3 bucket and are synced in
# before a run. CI is the baseline platform: font rendering differs between macOS
# and the Linux runner, so approving from a laptop stores images CI can never
# match. Local runs are a developer aid.
.PHONY: visual visual-a11y-gate visual-update visual-seed visual-verify-corpus visual-pull visual-status visual-sheet qa-validate qa-validate-ci qa-plan

# Run the visual suite against a deployed environment (needs baselines pulled).
#   make visual PROFILE=<profile>
visual:
	@echo "make visual: not available in this bundle; it needs the full repository (use make deploy to deploy)."; exit 1

# The node settings panel's accessibility gate: fails on any moderate-or-worse axe
# finding in a panel state, in dark and light, or on a broken keyboard walk.
#   make visual-a11y-gate PROFILE=<profile>   (needs `make visual-seed`)
visual-a11y-gate:
	cd frontend && pnpm run test:a11y:gate

# Re-record baselines. Review the diff before approving — this overwrites.
visual-update:
	@echo "make visual-update: not available in this bundle; it needs the full repository (use make deploy to deploy)."; exit 1

# Seed the deterministic corpus the suite renders. Idempotent: assets are keyed
# by storage URI, entities by mintKey, and everything else is find-then-create,
# so re-running converges rather than duplicating.
visual-seed:
	@echo "make visual-seed: not available in this bundle; it needs the full repository (use make deploy to deploy)."; exit 1

# Re-read every id in the corpus manifest. A corpus that seeded once and then had
# something deleted underneath it is exactly what produces a mystifying diff.
visual-verify-corpus:
	@echo "make visual-verify-corpus: not available in this bundle; it needs the full repository (use make deploy to deploy)."; exit 1

visual-pull:
	@echo "make visual-pull: not available in this bundle; it needs the full repository (use make deploy to deploy)."; exit 1

visual-status:
	@echo "make visual-status: not available in this bundle; it needs the full repository (use make deploy to deploy)."; exit 1

# Build a single reviewable HTML page of every approved baseline, dark/light side
# by side. A PASSING Playwright run attaches no images, so its report is a list
# of names — this is what a human actually reviews.
#   make visual-sheet            # local file
#   make visual-sheet INLINE=1   # one self-contained file (images embedded)
#   make visual-sheet SHARE=1    # also upload + presign a shareable link
SHARE ?=
INLINE ?=
visual-sheet:
	@echo "make visual-sheet: not available in this bundle; it needs the full repository (use make deploy to deploy)."; exit 1

# Static lint of the intent-spec library. No target, no browser, no cost — so
# this one belongs in CI now. It catches schema drift (two incompatible schemas
# coexist), specs with no Verify/Assert step, stale data-testid references, and
# unparseable YAML.
qa-validate:
	@echo "make qa-validate: not available in this bundle; it needs the full repository (use make deploy to deploy)."; exit 1

# What CI runs. Fails only on a spec that could not be parsed at all — see the
# comment on --strict-parse in qa/run.py for why this is not --strict.
qa-validate-ci:
	@echo "make qa-validate-ci: not available in this bundle; it needs the full repository (use make deploy to deploy)."; exit 1

# Emit execution packets for an agent to run.
#   make qa-plan QA_ARGS="--feature connectors"
QA_ARGS ?=
qa-plan:
	@echo "make qa-plan: not available in this bundle; it needs the full repository (use make deploy to deploy)."; exit 1

# Run ONLY the suites your current changes touch (Tier 1 — per story/task).
#
# Validation has three cadences; picking the wrong one wastes an hour:
#   Tier 0  per edit         pnpm test:file / pnpm test:dir     3-5s
#   Tier 1  per story/task   make test-scope                    seconds-1m
#   Tier 2  major boundary   make test                          ~10-15m
#
# Tier 2 belongs at a MAJOR BOUNDARY ONLY — every story in the epic/phase done, a
# switch between codebases, a contract change (contracts/, event shape, response
# envelope, DynamoDB key pattern, layer surface), or immediately before a CR or
# deploy. NOT once per story.
#
# Measured: one frontend feature dir 2.6s; whole frontend suite 131s; one backend
# domain ~25s; infra/tests ~3m55s (the dominant cost); nodes ~60s; layers ~30s-2m.
#
#   make test-scope                 # uncommitted work
#   make test-scope SINCE=main      # everything on this branch
#   make test-scope LIST=1          # print the plan, run nothing
#   make test-scope LINT=1          # also lint just the changed files
#
# It deliberately excludes the cross-cutting backend suites (architecture,
# guardrails, properties, shared) unless they changed — those exist to catch the
# coupling a narrow run cannot see, which is exactly why Tier 2 still exists.
SINCE ?=
LIST ?=
LINT ?=
test-scope:
	@bash scripts/test-scope.sh \
		$(if $(SINCE),--since $(SINCE),) \
		$(if $(LIST),--list,) \
		$(if $(LINT),--lint,)

# Regenerate the JSON Schema docs derived from the Pydantic source models (G11).
# Never hand-edit docs/api/*.schema.json — this is the only writer.
gen-schemas:
	cd backend && uv run --extra dev python ../scripts/lint-extensions.py --gen-schemas

# Regenerate the user guide's node reference from the node manifests + release
# records. Generated pages are never hand-edited; G11 fails if stale.
gen-docs: gen-schemas
	cd backend && uv run --extra dev python ../scripts/gen-node-reference.py

# Static gates over extensions/ (release records, manifests, derivations, docs).
# Failing by default (every gate, G1–G29); `make lint-extensions WARN=1` reports only.
lint-extensions:
	cd backend && uv run --extra dev python ../scripts/lint-extensions.py $(if $(filter 1,$(WARN)),--warn,)

# Run linters
lint:
	@echo "Linting Python code..."
	@echo "Linting extensions/ contract..."
	cd backend && uv run --extra dev python ../scripts/lint-extensions.py
	cd infra && uv run --extra dev ruff check .
	cd backend && uv run --extra dev ruff check .
	cd backend && uv run --extra dev ruff check ../layers/shared-utilities/python ../layers/shared-utilities/tests
	@echo "Checking Python formatting..."
# Mirrors the ruff-format pre-commit hook's files pattern, and the same three
# invocations in the CI lint job. `ruff check` does not report formatting, so
# without these a file can pass lint everywhere and still be rewritten by the
# hook the next time someone edits it. Run `make format` to fix findings.
	cd infra && uv run --extra dev ruff format --check .
	cd backend && uv run --extra dev ruff format --check .
	cd backend && uv run --extra dev ruff format --check ../layers/shared-utilities/python ../layers/shared-utilities/tests
	@echo "Type-checking infra (mypy at the infra/uv.lock versions)..."
	scripts/ci/mypy-infra.sh
	@echo "Linting TypeScript code..."
	cd frontend && pnpm run lint
# The CI `lint` job runs `pnpm lint && pnpm typecheck`. Without the typecheck
# here, `make lint` was a strict SUBSET of the gate it is documented to
# reproduce — it could pass locally while the job failed on a type error.
	cd frontend && pnpm run typecheck
# Deliberately NOT `cd backend/src/shared-node && pnpm run lint`. All four
# shared-node packages declare `"lint": "eslint src/"`, but eslint is declared as
# a dependency nowhere in that workspace and no eslint config exists there — the
# step fails with "eslint: command not found" and always has. It made this
# target, the one the CI job is documented to be reproducible with, impossible to
# pass locally: the gate went green while `make lint` was red, which is the exact
# disagreement this target exists to prevent. The CI `lint` job skips it for the
# same reason. Wiring eslint into those four packages is its
# own change; when that lands, add the step back HERE and in the CI job together.

# Format code
format:
	@echo "Formatting Python code..."
	cd infra && uv run --extra dev ruff format .
	cd backend && uv run --extra dev ruff format .
	cd backend && uv run --extra dev ruff format ../layers/shared-utilities/python ../layers/shared-utilities/tests
	@echo "Formatting TypeScript code..."
	cd frontend && pnpm run format

# Build the project with CPU optimization
build:
	@echo "Building frontend with CPU parallelization..."
	cd frontend && VITE_CXX_FLAGS=-j8 pnpm run build

# Interactive wizard that walks through environment setup and generates
# infra/deploy-config.yaml (validated against the CDK Pydantic schema).
# Prefers the infra virtualenv interpreter (has pydantic + pyyaml) and
# falls back to system python3 (wizard still works, validation is skipped).
deploy-configure:
	@if [ -x infra/.venv/bin/python ]; then \
		infra/.venv/bin/python scripts/deploy-configure.py $(if $(_PROFILE),--profile $(_PROFILE),); \
	else \
		python3 scripts/deploy-configure.py $(if $(_PROFILE),--profile $(_PROFILE),); \
	fi

# Check a deploy config before deploying it (existing-VPC design):
# the CDK app's own config model and merge, then read-only AWS CLI checks against
# each environment's account and region. CONFIG= defaults to infra/deploy-config.yaml;
# ENV= limits it to one environment (only when given on the command line, since ENV
# defaults to dev further down); OFFLINE=1 skips the AWS calls; PROFILE= is optional,
# without it the AWS CLI's default credentials apply.
validate-config:
	@$(PY) scripts/validate-config.py \
		$(if $(CONFIG),--config $(CONFIG),) \
		$(if $(filter command line environment,$(origin ENV)),--env $(ENV),) \
		$(if $(_PROFILE),--profile $(_PROFILE),) \
		$(if $(OFFLINE),--offline,)

# List VPCs, or with VPC=<vpc-id> its subnets, endpoints and free space, and print a
# suggested network block. Read-only. REGION= defaults to the AWS CLI's region.
network-discover:
	@$(PY) scripts/network-discover.py \
		$(if $(VPC),--vpc $(VPC),) \
		$(if $(REGION),--region $(REGION),) \
		$(if $(_PROFILE),--profile $(_PROFILE),)

# Overlay an external deploy config from S3 over infra/deploy-config.yaml (or
# CONFIG=). The S3 values win on every setting, the initial user included.
# Writes infra/deploy-config.effective.yaml and its stamp, never the hand-made
# file; `make deploy EXTERNAL_CONFIG=...` then deploys from it. The scripts that
# read the deploy config follow MEDIALAKE_DEPLOY_CONFIG, so export it to run
# other targets against the effective file:
#   export MEDIALAKE_DEPLOY_CONFIG=$(PWD)/infra/deploy-config.effective.yaml
EFFECTIVE_DEPLOY_CONFIG := $(abspath infra/deploy-config.effective.yaml)
resolve-config:
	@test -n "$(EXTERNAL)" || { echo "Refused: pass EXTERNAL=s3://<bucket>/<key>"; exit 1; }
	$(PY) scripts/resolve-deploy-config.py $(AWS_PROFILE_FLAG) \
		--external "$(EXTERNAL)" \
		--config "$(or $(CONFIG),infra/deploy-config.yaml)" \
		$(if $(VERSION),--version-id "$(VERSION)",) \
		$(if $(filter command line environment,$(origin ENV)),--environment "$(ENV)",) \
		$(if $(ALLOW_PREFIX_CHANGE),--allow-prefix-change,) \
		$(if $(DRY_RUN),--dry-run,--out "$(EFFECTIVE_DEPLOY_CONFIG)")

# Deploy CDK infrastructure
# Deploys all stacks in parallel (CDK handles dependency ordering)
# Increased concurrency from 3 to 5 for faster deployments
# EXTERNAL_CONFIG=s3://<bucket>/<key> (plus VERSION=, ALLOW_PREFIX_CHANGE=1) runs
# resolve-config first and deploys from the effective file.
deploy:
	@python3 -c "import aws_cdk, pydantic, yaml" 2>/dev/null || { \
		echo "❌ The CDK app's Python dependencies are not installed for python3."; \
		echo "   Run 'make venv' (or activate a venv and: pip install -r infra/requirements.txt)."; \
		exit 1; }
	@if [ ! -f infra/deploy-config.yaml ]; then \
		echo "❌ infra/deploy-config.yaml not found."; \
		echo "   Run 'make deploy-configure' to create it interactively,"; \
		echo "   or: cp infra/deploy-config.example.yaml infra/deploy-config.yaml"; \
		exit 1; \
	fi
	@echo "Deploying CDK infrastructure with parallel stack deployment..."
	@# Deliberately just `cdk deploy` — no pre-step, no post-step. A single
	@# `cdk deploy` is the whole contract: layer builds are triggered by
	@# LayerBuildStack during the deploy, the frontend is built and published by
	@# UserInterfaceStack, aws-exports.json is written by the UI deployment
	@# construct, the initial user comes from InitialUserStack and the default
	@# pipelines from PipelineHydrationStack. Nothing here is required to make the
	@# environment work, so nothing here runs.
	@#
	@# The completeness gate is NOT wired in. It cannot be part of the deploy
	@# anyway — the failure it reports is `cdk deploy` abandoning the stacks
	@# queued behind a failure, and a checker inside the deploy would be abandoned
	@# with them. It runs in CI, where it costs a human nothing, and is available
	@# on demand as `make deploy-completeness-check`.
	@# EXTERNAL_CONFIG is the one opt-in pre-step: the overlay must be resolved
	@# before the app runs, once, so every app run sees the same S3 object.
ifneq ($(EXTERNAL_CONFIG),)
	$(MAKE) --no-print-directory resolve-config EXTERNAL="$(EXTERNAL_CONFIG)" DRY_RUN=
	MEDIALAKE_DEPLOY_CONFIG="$(EFFECTIVE_DEPLOY_CONFIG)" JSII_DEPRECATED=quiet \
		cdk deploy --all --concurrency 3 --require-approval never $(AWS_PROFILE_FLAG)
else
	JSII_DEPRECATED=quiet cdk deploy --all --concurrency 3 --require-approval never $(AWS_PROFILE_FLAG)
endif

# Full deploy from a clean tree only. Runs `make synth` and `make deploy`
# unchanged, then fails loudly if the tree changed while they ran or
# /source/revision records -dirty. REGION is required and refused before the
# synth when unset, because a read without a Region uses the profile's Region
# (see the false failure recorded in scripts/check-deploy-completeness.py).
deploy-clean:
	@test -n "$(RESOURCE_PREFIX)" || { echo "RESOURCE_PREFIX unresolved"; exit 1; }
	@test -n "$(REGION)" || { echo "Refused: pass REGION=<the deploy Region of ENV>; the final read never guesses it."; exit 1; }
	@test -z "$$(git status --porcelain)" || { git status --porcelain; \
		echo "Refused: the tree is not clean. Commit every change first."; exit 1; }
	$(MAKE) synth
	$(MAKE) deploy
	@test -z "$$(git status --porcelain)" || { git status --porcelain; \
		echo "FAILED: the tree changed during the deploy; /source/revision may record -dirty."; exit 1; }
	@REV=$$(aws ssm get-parameter --name "/$(RESOURCE_PREFIX)/$(ENV)/source/revision" --region "$(REGION)" \
		--query Parameter.Value --output text $(AWS_PROFILE_FLAG) --no-cli-pager) || { \
		echo "FAILED: could not read /source/revision in $(REGION). The deploy finished; re-run only the read."; exit 1; }; \
	case "$$REV" in *-dirty) echo "FAILED: /source/revision is $$REV"; exit 1;; esac; \
	echo "Deployed $$REV from a clean tree."

# Deploy only the agents stack, after the runtime-only guard and its own synth.
# The guard (scripts/agents-live-check/assert_runtime_only.py) refuses a dirty
# tree, a missing/unknown/non-ancestor /source/commit, a -dirty /source/revision,
# and a diff that touches anything a full deploy would change. The synth runs
# here, through the same wrapper as `make synth`, so no library step skips it.
deploy-agents:
	@echo "make deploy-agents: not available in this bundle; it needs the full repository (use make deploy to deploy)."; exit 1

# Run the agents dev-account live check (scripts/agents-live-check/). REGION is
# required and refused before any AWS call. Modes come from the flags:
# PHASE=<n> (full), ONLY=turn LIB=<library>, ROLLBACK=1, BASELINE=1, BOOTSTRAP=1,
# TEARDOWN=1. With no AWS access the run stops at P1 with its message.
agents-live-check:
	@echo "make agents-live-check: not available in this bundle; it needs the full repository (use make deploy to deploy)."; exit 1

# Verify every SYNTHESIZED stack actually deployed and is COMPLETE. A mid-run
# stack failure makes `cdk deploy` abort the REMAINING stacks silently — the
# environment looks deployed (N stacks CREATE_COMPLETE) while core features
# are broken because a later stack never existed.
#
# Deliberately NOT part of `make deploy`: a single `cdk deploy` is the deploy
# contract and must not require a step before or after it. This is a diagnostic
# you run when you suspect a partial deploy, and it runs automatically in CI.
#
# Pass REGION=<deploy Region> when the profile has none: without a Region the read
# lists the wrong Region and reports every stack missing.
deploy-completeness-check:
	@echo "Checking deploy completeness (synthesized vs deployed stacks)..."
	@if [ -x infra/.venv/bin/python ]; then PY=infra/.venv/bin/python; else PY=python3; fi; \
	$$PY scripts/check-deploy-completeness.py \
		$(if $(_PROFILE),--profile $(_PROFILE),) \
		$(if $(REGION),--region $(REGION),)

# Post-deploy smoke check: self-test every domain and fail on an `error` band.
#
# This is the only check that catches a deploy which CloudFormation reported as
# successful but which left a domain unable to serve a request — a stale layer ARN,
# a module missing from the package, a handler path that no longer matches. None of
# those produce a CloudFormation error, and a Lambda nobody has invoked produces no
# CloudWatch signal either, so without this the first symptom is a user request
# failing at some arbitrary later time.
#
# Non-fatal on its own: `|| exit 1` is deliberate on `deploy` but the target is also
# runnable alone, which is what makes it usable against an already-deployed
# environment. Pass STRICT=1 to fail on degraded and unknown as well.
post-deploy-check:
	@echo "Running the post-deploy health smoke check..."
	@if [ -x infra/.venv/bin/python ]; then PY=infra/.venv/bin/python; else PY=python3; fi; \
	$(if $(REGION),AWS_DEFAULT_REGION=$(REGION) ,)$$PY scripts/post-deploy-health-check.py \
		$(if $(_PROFILE),--profile $(_PROFILE),) $(if $(REGION),--region $(REGION),) \
		--environment $(or $(ENVIRONMENT),dev) \
		$(if $(STRICT),--strict,)

# Deploy only the Auth stack, or only the UI stack (the Auth stack must already be
# deployed). Stack ids are {resource_prefix}-{environment}-<Name> (infra/app.py).
# Each also deploys the deployment-validation stack: it writes /source/revision,
# which otherwise keeps recording the previous commit. --exclusively keeps the
# dependency stacks out of a single-stack deploy.
deploy-auth:
	@test -n "$(RESOURCE_PREFIX)" || { echo "RESOURCE_PREFIX unresolved"; exit 1; }
	@echo "Deploying $(RESOURCE_PREFIX)-$(ENV)-AuthStack..."
	JSII_DEPRECATED=quiet cdk deploy $(RESOURCE_PREFIX)-$(ENV)-AuthStack \
		$(RESOURCE_PREFIX)-$(ENV)-deployment-validation --exclusively \
		-c environment=$(ENV) --require-approval never $(AWS_PROFILE_FLAG)

deploy-ui:
	@test -n "$(RESOURCE_PREFIX)" || { echo "RESOURCE_PREFIX unresolved"; exit 1; }
	@echo "Deploying $(RESOURCE_PREFIX)-$(ENV)-UIStack..."
	JSII_DEPRECATED=quiet cdk deploy $(RESOURCE_PREFIX)-$(ENV)-UIStack \
		$(RESOURCE_PREFIX)-$(ENV)-deployment-validation --exclusively \
		-c environment=$(ENV) --require-approval never $(AWS_PROFILE_FLAG)

# Destroy CDK infrastructure (clears SSM cache first to avoid stale values on redeploy)
destroy:
	@echo "Clearing cached SSM parameter lookups from cdk.context.json..."
	@$(MAKE) clear-ssm-cache
	@echo "Destroying CDK infrastructure..."
	JSII_DEPRECATED=quiet cdk destroy --all --require-approval never --concurrency 3 $(AWS_PROFILE_FLAG)

# Clear cached SSM parameter lookups from cdk.context.json
# This prevents stale Cognito/auth values after destroy + redeploy
clear-ssm-cache:
	@echo "Removing cached SSM parameters from cdk.context.json..."
	@if [ -f cdk.context.json ]; then \
		if command -v jq >/dev/null 2>&1; then \
			jq 'with_entries(select(.key | startswith("ssm:") | not))' cdk.context.json > cdk.context.json.tmp && \
			mv cdk.context.json.tmp cdk.context.json && \
			echo "SSM cache cleared successfully."; \
		else \
			echo "Warning: jq not installed. Manually remove SSM entries from cdk.context.json"; \
			echo "SSM entries start with 'ssm:account=' prefix"; \
		fi \
	else \
		echo "No cdk.context.json found, nothing to clear."; \
	fi

# Show CDK diff
# Routed through scripts/cdk_quiet.py to drop known false-positive jsii deprecation
# warnings emitted by aws-cdk-lib internals (see the script header for details).
diff:
	python3 scripts/cdk_quiet.py diff $(AWS_PROFILE_FLAG)

# Synthesize CloudFormation templates
# Routed through scripts/cdk_quiet.py to drop known false-positive jsii deprecation
# warnings emitted by aws-cdk-lib internals (see the script header for details).
synth:
	python3 scripts/cdk_quiet.py synth $(AWS_PROFILE_FLAG)

# Clean build artifacts
clean:
	@echo "Cleaning build artifacts..."
	rm -rf infra/cdk.out
	rm -rf frontend/dist
	rm -rf frontend/node_modules/.vite
	find . -type d -name "__pycache__" -exec rm -rf {} + 2>/dev/null || true
	find . -type d -name ".pytest_cache" -exec rm -rf {} + 2>/dev/null || true
	@echo "Done!"

# Infrastructure-specific targets
.PHONY: test-infra lint-infra test-agent-runtime

# TWO invocations on purpose. The provisioner Lambda imports its siblings flat,
# so running it in the same process as tests/ collides its `handler` module with
# custom_resources/seed_permission_sets/handler.py and fails 5 tests that pass
# when each suite runs alone. See the testpaths comment in infra/pyproject.toml.
#
# `uv run --extra dev` everywhere: the dev extra carries pytest, ruff and
# opensearch-py, and plain `uv run` does NOT install an extra. Asking for it
# explicitly is what makes the provisioner suite runnable at all.
#
# The jsii package cache is off for tests: jsii refuses a cache whose parent
# directories it does not trust (on a Cloud Desktop /local/home belongs to
# `nobody`), and then ~3,700 infra tests error at import. Override with
# JSII_TEST_CACHE=enabled where the cache is safe.
JSII_TEST_CACHE ?= disabled
test-infra:
	cd infra && JSII_RUNTIME_PACKAGE_CACHE=$(JSII_TEST_CACHE) uv run --extra dev python -m pytest tests/ -v
	cd infra && JSII_RUNTIME_PACKAGE_CACHE=$(JSII_TEST_CACHE) uv run --extra dev python -m pytest constructs/data/opensearch/provisioner/tests -v

lint-infra:
	cd infra && uv run --extra dev ruff check .

# Frontend-specific targets
.PHONY: test-frontend lint-frontend build-frontend fetch-aws-exports

test-frontend:
	cd frontend && pnpm run test:run

lint-frontend:
	cd frontend && pnpm run lint

# Node.js shared packages targets
.PHONY: test-node lint-node

# Typecheck here too: vitest strips types without checking them, so a type error
# in shared-node passed this target (and the CI `test` job that runs it).
test-node:
	cd backend/src/shared-node && pnpm test
	cd backend/src/shared-node && pnpm typecheck

lint-node:
	cd backend/src/shared-node && pnpm run lint

# Pipeline-node and Lambda-layer suites
#
# Both go through a script rather than a bare pytest because each needs one
# process per suite — the node suites all live in a directory called `tests` so
# their conftests collide, and their handlers import as bare `handler` so
# siblings shadow each other in sys.modules. See each script's header.
.PHONY: test-nodes test-layers

# Every node's own suite plus the shared cross-node checks (~60s).
#   make test-nodes                       # all
#   make test-nodes NODES="map-items"     # one or more nodes
NODES ?=
test-nodes:
	./scripts/ci/node-suites.sh $(NODES)

# The interface agent runtime's checks that need the REAL pinned Strands (the
# node-suites run uses a stub strands): the skills plugin and the thinking-block
# binding across chat turns, from requirements.txt. `-p ag_ui.core -p ag_ui_strands`
# imports the real AG-UI packages before conftest.py, which stubs them otherwise.
test-agent-runtime:
	# Every interface-agent version folder, the published ones included.
	for v in 1.0.0 1.1.0; do \
		(cd extensions/agents/interface-agent/$$v && uv run --no-project --python 3.13 \
			--with-requirements requirements.txt --with 'pytest>=8' \
			python -m pytest -p ag_ui.core -p ag_ui_strands \
			tests/test_skills_plugin_real.py tests/test_thinking_binding_real.py \
			tests/test_frontend_tools_roundtrip.py tests/test_prompt_tools.py \
			-q -rs -p no:cacheprovider) || exit 1; \
	done
	# The LangGraph specialist's suite against its pinned set (real langgraph; the
	# backend env that node-suites.sh uses has none, so its graph tests skip there).
	cd extensions/agents/langgraph-specialist/1.0.0 && uv run --no-project --python 3.13 \
		--with-requirements requirements.txt --with 'pytest>=8' --with jsonschema --with referencing \
		python -m pytest tests -q -p no:cacheprovider

# shared-utilities + node-middleware-python layer suites (~30s).
test-layers:
	./scripts/ci/layer-tests.sh

build-frontend:

# Fetch aws-exports.json from deployed UI bucket for local development
# Usage: make fetch-aws-exports ENV=dev PROFILE=<profile>
# Note: Downloads to frontend/public/ for Vite dev server (serves static files from public/)
ENV ?= dev
# Resource prefix for SSM paths (/<prefix>/<env>/...). Resolved by
# scripts/get-resource-prefix.py: deploy-config.yaml (per-env override, then
# global) > base-config.json. Override with RESOURCE_PREFIX=. There is NO
# hardcoded fallback — an unresolvable prefix fails the recipe instead of
# silently targeting the wrong SSM paths.
RESOURCE_PREFIX ?= $(shell python3 scripts/get-resource-prefix.py $(ENV) 2>/dev/null)
fetch-aws-exports:
	@if [ -z "$(RESOURCE_PREFIX)" ]; then \
		echo "Error: could not resolve RESOURCE_PREFIX (see scripts/get-resource-prefix.py). Set RESOURCE_PREFIX= explicitly."; \
		exit 1; \
	fi
	@echo "Fetching aws-exports.json from deployed UI bucket ($(ENV))..."
	@mkdir -p frontend/public
	@BUCKET_NAME=$$(aws ssm get-parameter --name "/$(RESOURCE_PREFIX)/$(ENV)/ui-bucket-name" --query 'Parameter.Value' --output text $(AWS_PROFILE_FLAG) 2>/dev/null || echo "") && \
	if [ -z "$$BUCKET_NAME" ] || [ "$$BUCKET_NAME" = "None" ]; then \
		echo "Error: Could not find UI bucket SSM parameter /$(RESOURCE_PREFIX)/$(ENV)/ui-bucket-name"; \
		echo "Make sure the stack is deployed: cd infra && cdk deploy --all -c environment=$(ENV)"; \
		exit 1; \
	fi && \
	echo "Downloading from s3://$$BUCKET_NAME/aws-exports.json..." && \
	aws s3 cp "s3://$$BUCKET_NAME/aws-exports.json" frontend/public/aws-exports.json $(AWS_PROFILE_FLAG) && \
	echo "Done! aws-exports.json saved to frontend/public/"

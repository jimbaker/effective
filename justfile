# effective: dev recipes. Run `just` to list.
set dotenv-load
# Pass recipe args as real positional args ("$@") so quoting survives.
set positional-arguments

# A tree that holds more than this repository ships adds its recipes here.
import? 'private.just'

DATABASE_URL := env_var_or_default("DATABASE_URL", "postgresql://effective:effective@localhost:5432/effective")
PG_URL := "${DATABASE_URL:-postgresql://effective:effective@localhost:${PGTEST_PORT:-5432}/effective}"

# A pinned test-ordering seed so the gates (`test`, `check`, `cov`) are deterministic.
# pytest-randomly still shuffles, at this seed. Shake on demand with `GATE_SEED=$RANDOM just cov`.
GATE_SEED := env_var_or_default("GATE_SEED", "0")

# List recipes
default:
    @just --list

# --- dev loop ---

# Install / sync dependencies
install:
    uv sync

# Whether `test` samples the costliest crash sweeps on Postgres (`tests/_sweeps.py`): 1 or 0
sample_sweeps := "1"

# The test suite, seed-pinned, against the test Postgres on `PGTEST_PORT` (5432 by default). The
# session refuses to start when Postgres is down: run `just pgt-up`. Each xdist worker gets its own copy of a template
# database. Tests spread one at a time, except a file marked with an `xdist_group`, which shares
# state across its tests and runs on one worker.
[doc("The test suite, sampling the costliest crash sweeps on Postgres")]
test: key-registry
    EFFECTIVE_SAMPLE_SWEEPS={{sample_sweeps}} DATABASE_URL="{{PG_URL}}" uv run pytest -q -n auto --randomly-seed={{GATE_SEED}} -m "not odoo and not tavily and not claude"

[doc("The test suite with every sweep whole: run it before a merge or a release")]
test-full:
    just sample_sweeps=0 test

# Pytest on the given files or node ids, against the test Postgres, without coverage:
# `just pytest tests/test_root_scope.py`. The run a reviewer or a single-file check uses.
pytest *ARGS:
    DATABASE_URL="{{PG_URL}}" uv run pytest -q --no-cov "$@"

# Infra-free tests only, skipping every Postgres test: the override `EFFECTIVE_SKIP_PG` gives,
# for a run the user has said may go without the reference engine.
test-fast: key-registry
    EFFECTIVE_SKIP_PG=1 DATABASE_URL="postgresql://dead:dead@127.0.0.1:1/dead" uv run pytest -q -n auto --no-cov -m "not odoo and not tavily and not claude"

# The durable lane alone.
pgt-test:
    DATABASE_URL="{{PG_URL}}" uv run pytest tests/test_conformance.py tests/test_absurd_integration.py tests/test_replay_crash.py tests/test_replay_improve.py tests/test_replay_permission.py tests/test_spawned_subagent.py tests/test_skills_durable.py tests/test_absurd_seed_reader.py tests/test_parked_reader.py tests/test_durable_voi_bridge_absurd.py tests/test_fork_sweep.py tests/test_fork_sweep_absurd.py tests/test_carrier_audit.py tests/test_respawn_hazards_pending.py tests/test_durable_sleep_and_drain_depth.py tests/test_grant_aliasing.py tests/test_await_occurrence_walks.py tests/test_placement_visible_to_domain_layer.py tests/test_span_key_joins_the_tape.py tests/test_machine_telemetry_joins_the_tape.py tests/test_worker_death.py tests/test_settle.py tests/test_race_durable.py -v

# Lint: ruff, the effect-boundary and key rules, the f-string and flatten gates, and ty.
lint:
    uv run python -m effective.gates

# Type-check alone
typecheck:
    uvx ty@0.0.73 check --python .venv

# TARGET is the `path:line` that DEFINES the symbol, here or in a package `.venv` holds:
# `just whouses src/effective/budget.py:171 --all --references`. Run it before a rename, a move, or a
# dependency swap. `--all` also lists where each other candidate resolved, and `--references`
# compares `ty`'s own search.
# List a symbol's uses through the type checker
whouses TARGET *FLAGS:
    target="$1"; shift; uv run python scripts/whouses.py "$target" src tests scripts examples "$@"

# Format and autofix
fmt:
    uv run ruff format src tests examples scripts
    uv run ruff check --fix src tests examples scripts

# Dangling links in docs/ and wiki/
docs-check *ARGS:
    uv run python scripts/link_check.py "$@"
    uv run python scripts/formal_modules.py --check
    uv run python scripts/formal_teeth.py

# Wiki [[links]] and orphan pages
wiki-lint *ARGS:
    uv run python scripts/wiki_lint.py "$@"

# Key-shape sweep, gated against its baseline
key-check *ARGS:
    uv run python scripts/key_sweep.py --gate "$@"

# Key-shape sweep, as a report
key-sweep *ARGS:
    uv run python scripts/key_sweep.py "$@"

# Write build/key-registry.json, the source map of every key namespace production mints
key-registry:
    uv run python -m effective.lint --key-registry

# Browse the key registry
key-view *ARGS:
    uv run python scripts/key_view.py "$@"

# Mermaid fences: a syntax check, milliseconds (defaults to README.md, docs/, wiki/)
lint-mermaid *ARGS:
    uv run python scripts/lint_mermaid.py "$@"

# Render each Mermaid fence in FILE to PNG under build/mermaid/<stem>/, to look at before
# committing. mmdc runs in the digest-pinned image from infra/mermaid/PIN.txt, offline
mermaid-render FILE WIDTH="1400":
    #!/usr/bin/env bash
    set -euo pipefail
    digest=$(awk '$1 == "digest:" {print $2}' infra/mermaid/PIN.txt)
    image=$(awk '$1 == "image:" {print $2}' infra/mermaid/PIN.txt)
    out="build/mermaid/$(basename "{{FILE}}" .md)"
    rm -rf "$out" && mkdir -p "$out"
    uv run python -c 'import sys, pathlib; from scripts.lint_mermaid import fences; [pathlib.Path(sys.argv[2], f"{i:02d}.mmd").write_text(b) for i, b in enumerate(fences(pathlib.Path(sys.argv[1]).read_text()))]' "{{FILE}}" "$out"
    for f in "$out"/*.mmd; do
      podman run --rm --network=none --userns=keep-id --user "$(id -u):$(id -g)" \
        -v "$PWD/$out":/data:Z -w /data "$image@$digest" \
        -i "$(basename "$f")" -o "$(basename "${f%.mmd}").png" -b white -w {{WIDTH}} >/dev/null
    done
    echo "rendered $(ls "$out"/*.png | wc -l) diagram(s) to $out"

# Validate a span file as OTLP (offline, free)
eval-jsonl FILE:
    uv run python -m effective.telemetry {{FILE}}

# Toolchain preconditions: a green gate is green on the toolchain it ran on
preflight *ARGS:
    uv run python scripts/preflight.py "$@"

# The tree's locks, settings, and install commands. `gates` runs it first, since `uv run` in any
# other recipe installs what the lock names, and `--no-project` installs nothing. `lint` reads the
# environments too, once they are up to date.
[doc("Packages no one has reviewed, in the locks, settings, and install commands")]
packages:
    uv run --no-project --offline python -IS src/effective/sweeps/packages.py --files

# Every gate but the tests
gates: packages preflight lint docs-check wiki-lint key-check

# The gate: `gates` and the test suite
check: gates test

# The gate with every sweep whole: run it before a merge or a release
check-full: gates test-full

# Coverage gate: full suite against the test Postgres, enforcing 90%. The durable paths need a
# real backend to execute, so the number is only meaningful with Postgres up.
cov:
    #!/usr/bin/env bash
    set -eo pipefail
    if podman ps -q --filter name=effective-pg-test | grep -q .; then
        ours=0   # someone else's container: leave it as we found it
    else
        ours=1
    fi
    just pgt-up
    if [ "$ours" = 1 ]; then trap 'just pgt-down' EXIT; fi
    DATABASE_URL="{{PG_URL}}" \
        uv run pytest -q -n auto --cov-fail-under=90 --randomly-seed={{GATE_SEED}} -m "not odoo and not tavily and not claude"

# Per-test coverage contexts, for asking which test covers a line
cov-contexts *ARGS:
    #!/usr/bin/env bash
    set -eo pipefail
    if podman ps -q --filter name=effective-pg-test | grep -q .; then
        ours=0
    else
        ours=1
    fi
    just pgt-up
    if [ "$ours" = 1 ]; then trap 'just pgt-down' EXIT; fi
    COVERAGE_FILE=.coverage-contexts COVERAGE_CORE=pytrace \
    DATABASE_URL="{{PG_URL}}" \
        uv run pytest -q --dist no --randomly-seed={{GATE_SEED}} -m "not odoo and not tavily and not claude" \
            --cov=effective --cov=agent --cov-context=test --cov-report= "$@"
    echo "wrote .coverage-contexts; query it with scripts/cov_contexts.py"

# --- examples ---

# The terminal run viewer, on a demo run
tui-demo *args: key-registry
    uv run python examples/tui_demo.py "$@"

# The terminal run viewer
tui *args: key-registry
    uv run python -m tui "$@"

# The agent firm's operating pages over Bob's case, in `build/firm`
dashboard *ARGS:
    #!/usr/bin/env bash
    set -euo pipefail
    mkdir -p build/firm && cd build/firm
    [ -e firm.db ] || uv run firm case request sla-cap --store firm.db | uv run firm run start - --store firm.db
    uv run firm serve --store firm.db "$@"

# --- graph layout (elkjs, sandboxed) ---

elk-image:
    podman build -t effective-elk:0.12.0 infra/elkjs/

elk-setup:
    #!/usr/bin/env bash
    set -eo pipefail
    cd infra/elkjs && npm ci --ignore-scripts --no-audit --no-fund
    for entry in elk.bundled.js elk-worker.min.js; do
        expect=$(awk -v k="$entry.sha256" '$1==k{print $2}' PIN.txt)
        actual=$(sha256sum "node_modules/elkjs/lib/$entry" | cut -d' ' -f1)
        [ "$expect" = "$actual" ] || { echo "$entry sha256 MISMATCH: $expect != $actual" >&2; exit 1; }
        echo "$entry OK: $actual"
    done

# These tests use no Postgres, so the session's check is waived.
elk-test:
    EFFECTIVE_SKIP_PG=1 uv run pytest tests/test_graphlayout.py tests/test_graphlayout_elkjs.py -q --no-cov

elk-demo:
    uv run python -m effective.graph.layout.demo

# --- formal models (Lean + Quint, pinned per machine) ---

# Once per machine: quint via `npm ci`, Apalache fetched and sha256-verified
formal-setup:
    bash scripts/formal_setup.sh

formal-quint:
    bash scripts/formal_quint_container.sh

formal-quint-host:
    #!/usr/bin/env bash
    set -eo pipefail
    QUINT="$PWD/infra/formal/node_modules/.bin/quint"
    [ -x "$QUINT" ] || { echo "no pinned quint: run 'just formal-setup' first" >&2; exit 1; }
    (cd formal/quint && for spec in *.qnt; do "$QUINT" typecheck "$spec"; done)
    python3 scripts/quint_index.py --host | diff -u formal/quint/declarations.txt - \
      || { echo "formal/quint/declarations.txt is stale: run just formal-quint-index" >&2; exit 1; }
    python3 scripts/quint_traces.py --host --check
    echo "formal-quint-host: OK"

# Regenerate the Quint declaration index docs-check reads (ARGS: --host for the host quint)
formal-quint-index *ARGS:
    python3 scripts/quint_index.py --write formal/quint/declarations.txt {{ARGS}}

# Rewrite the formal READMEs' module tables from the declaration indexes
formal-modules:
    uv run python scripts/formal_modules.py

# Regenerate the counterexample traces the tests replay on the code (ARGS: --host for the host quint)
formal-traces *ARGS:
    python3 scripts/quint_traces.py {{ARGS}}

# Lean build, the vectors checked fresh, and the quint typecheck (seconds)
formal:
    #!/usr/bin/env bash
    set -eo pipefail
    export PATH="$HOME/.elan/bin:$PATH"
    times=$(mktemp); trap 'rm -f "$times"' EXIT
    # Each step's time goes to the timing log (scripts/formal_timing.py).
    timed() {
      local label=$1 start=$EPOCHREALTIME; shift
      "$@"
      printf '%s\t%s\n' "$label" "$(awk "BEGIN { print $EPOCHREALTIME - $start }")" >> "$times"
    }
    stale_index() {
      python3 scripts/quint_index.py | diff -u formal/quint/declarations.txt - \
        || { echo "formal/quint/declarations.txt is stale: run just formal-quint-index" >&2; exit 1; }
    }
    t0=$EPOCHREALTIME
    timed "lake build" bash -c 'cd formal/lean && lake build'
    timed "vectors" just formal-vectors-check
    timed "quint typecheck" just formal-quint
    timed "quint index" stale_index
    timed "traces" python3 scripts/quint_traces.py --check
    printf 'total\t%s\n' "$(awk "BEGIN { print $EPOCHREALTIME - $t0 }")" >> "$times"
    python3 scripts/formal_timing.py formal < "$times"
    echo "formal: lean build, fresh vectors, indexes and traces, quint typecheck OK"

# Regenerate the conformance vectors the Python tests read
formal-vectors:
    #!/usr/bin/env bash
    set -eo pipefail
    export PATH="$HOME/.elan/bin:$PATH"
    (cd formal/lean && lake build enforce_vectors >/dev/null 2>&1 \
      && lake exe enforce_vectors 2>/dev/null) > formal/enforce_vectors.json
    (cd formal/lean && lake build decide_vectors >/dev/null 2>&1 \
      && lake exe decide_vectors 2>/dev/null) > formal/decide_vectors.json
    (cd formal/lean && lake build choice_vectors >/dev/null 2>&1 \
      && lake exe choice_vectors 2>/dev/null) > formal/choice_vectors.json
    (cd formal/lean && lake build govern_vectors >/dev/null 2>&1 \
      && lake exe govern_vectors 2>/dev/null) > formal/govern_vectors.json
    (cd formal/lean && lake build retry_vectors >/dev/null 2>&1 \
      && lake exe retry_vectors 2>/dev/null) > formal/retry_vectors.json
    (cd formal/lean && lake build retry_label_vectors >/dev/null 2>&1 \
      && lake exe retry_label_vectors 2>/dev/null) > formal/retry_label_vectors.json
    (cd formal/lean && lake build config_vectors >/dev/null 2>&1 \
      && lake exe config_vectors 2>/dev/null) > formal/config_vectors.json
    (cd formal/lean && lake build secret_vectors >/dev/null 2>&1 \
      && lake exe secret_vectors 2>/dev/null) > formal/secret_vectors.json
    (cd formal/lean && lake build firm_vectors >/dev/null 2>&1 \
      && lake exe firm_vectors 2>/dev/null) > formal/firm_vectors.json
    (cd formal/lean && lake build scope_vectors >/dev/null 2>&1 \
      && lake exe scope_vectors 2>/dev/null) > formal/scope_vectors.json
    (cd formal/lean && lake build key_vectors >/dev/null 2>&1 \
      && lake exe key_vectors 2>/dev/null) > formal/key_vectors.json
    (cd formal/lean && lake build ledger_vectors >/dev/null 2>&1 \
      && lake exe ledger_vectors 2>/dev/null) > formal/ledger_vectors.json
    (cd formal/lean && lake build decl_index >/dev/null 2>&1 \
      && lake exe decl_index 2>/dev/null) > formal/lean/declarations.txt
    echo "formal-vectors: regenerated formal/{enforce,decide,choice,govern,retry,retry_label,config,secret,firm,scope,key,ledger}_vectors.json and formal/lean/declarations.txt"

# The committed conformance vectors are the ones the Lean models emit now
formal-vectors-check:
    #!/usr/bin/env bash
    set -eo pipefail
    export PATH="$HOME/.elan/bin:$PATH"
    for name in enforce decide choice govern retry retry_label config secret firm scope key ledger; do
      (cd formal/lean && lake build "${name}_vectors" >/dev/null 2>&1 && lake exe "${name}_vectors" 2>/dev/null) \
        | diff -u "formal/${name}_vectors.json" - \
        || { echo "formal/${name}_vectors.json is stale: run just formal-vectors" >&2; exit 1; }
    done
    (cd formal/lean && lake build decl_index >/dev/null 2>&1 && lake exe decl_index 2>/dev/null) \
      | diff -u formal/lean/declarations.txt - \
      || { echo "formal/lean/declarations.txt is stale: run just formal-vectors" >&2; exit 1; }
    echo "formal-vectors-check: the committed vectors and declaration index match the models"

formal-image:
    podman build -t effective-formal:0.35.0-0.62.4 infra/formal/

# Every registered model check, sandboxed (rootless Podman, no network)
formal-verify:
    bash scripts/formal_verify_container.sh

formal-verify-host:
    bash scripts/formal_verify.sh

# --- test infrastructure (rootless Podman) ---

# Start and bootstrap the digest-pinned test Postgres: role, db, Absurd schema, migrations
pgt-up:
    bash scripts/pgtest_up.sh

pgt-down:
    podman rm -f effective-pg-test

pgt-clean:
    DATABASE_URL="{{PG_URL}}" uv run python scripts/pgtest_clean.py

redis-up:
    bash scripts/redistest_up.sh

redis-down:
    podman rm -f effective-redis-test

redis-probe:
    EFFECTIVE_SKIP_PG=1 EFFECTIVE_REQUIRE_REDIS=1 REDIS_URL="redis://localhost:${REDISTEST_PORT:-6379}/0" uv run pytest tests/test_redis_streams_probe.py -v --no-cov

# Odoo Community for the AR firm's ERP port: a pod with its own Postgres and a `spike` database
odoo-up:
    bash scripts/odoo_up.sh

odoo-down:
    podman pod rm -f effective-odoo

# Every test marked `odoo`, with the live Odoo required, against a running `odoo-up` and `pgt-up`:
# run it when the ERP adapter, the scripted Odoo or Odoo's version changes
odoo-test:
    EFFECTIVE_REQUIRE_ODOO=1 DATABASE_URL="{{PG_URL}}" uv run pytest -q -n auto --no-cov -m odoo

# The one test marked `tavily`, which sends a single basic search (one credit) to Tavily with
# `TAVILY_API_KEY` from the environment: run it when the Tavily adapter or Tavily's API changes
tavily-test:
    EFFECTIVE_SKIP_PG=1 uv run pytest -q --no-cov -m tavily -p no:randomly tests/test_tavily_live.py

# Every test marked `claude`, which asks `claude -p` to read a few short pages, for a cent or so at
# list price: run it when deep research's prompt for its reader, or the model that reads, changes
claude-test:
    EFFECTIVE_SKIP_PG=1 uv run pytest -q --no-cov -m claude -p no:randomly tests/test_deep_research_reader_live.py

# The agent firm's evidence from a checkout: the services first, then the example, every suite the
# firm's claims cite with Postgres and Odoo required, and both formal lanes. A skipped test fails
# it. Once per machine before it: `just formal-setup` and `just formal-image`.
evidence:
    #!/usr/bin/env bash
    set -euo pipefail
    just pgt-up
    just odoo-up
    (cd "$(mktemp -d)" && PATH="{{justfile_directory()}}/.venv/bin:$PATH" bash "{{justfile_directory()}}/src/examples/agentfirm/resolve.sh")
    uv run python -m examples.agentfirm.gaps
    mkdir -p build
    EFFECTIVE_REQUIRE_ODOO=1 DATABASE_URL="{{PG_URL}}" uv run pytest \
      tests/test_agentfirm_*.py tests/test_govern_conformance.py \
      tests/test_enforce_measured_conformance.py tests/test_pareto_laws.py tests/test_effect.py \
      tests/test_shape_conformance.py tests/test_conformance.py tests/test_telemetry_otlp.py \
      tests/test_span_key_joins_the_tape.py -q -rs --no-cov -p no:cacheprovider | tee build/evidence.log
    if grep -q '^SKIPPED' build/evidence.log; then echo "evidence: a test skipped" >&2; exit 1; fi
    just formal
    just formal-verify
    echo "evidence: the example, every cited suite with no skip, and both formal lanes"

# The whole suite on a free-threaded CPython, against the test Postgres, to exercise the thread
# interleavings that only a run without the GIL reaches; every worker fails a test during which
# the GIL comes back on. The venv holds the `free-threaded` group, which is `dev` without the `coding` and
# `binary` extras (neither ships a free-threaded wheel). A test that needs `coding` is skipped
# with that reason, and `just test` runs it. Twelve workers keep the run under the test
# server's 200 connections, which twenty free-threaded workers can exceed.
test-free-threaded: key-registry
    UV_PROJECT_ENVIRONMENT=build/venv-ftt uv sync --quiet --frozen --python "cpython-$(cut -d+ -f1 .python-version)+freethreaded" --no-default-groups --group free-threaded
    EFFECTIVE_PYTHON_BUILD=freethreaded EFFECTIVE_GIL_FREE=1 PYTHON_GIL=0 PSYCOPG_IMPL=python DATABASE_URL="{{PG_URL}}" build/venv-ftt/bin/python scripts/gil_free_pytest.py -q -n 12 --no-cov -p no:cacheprovider -m "not odoo and not tavily and not claude"

# The race suites on a free-threaded CPython, failing if the GIL comes back on. The venv holds the
# core, the `judge` extra and the `race` group, whole, so the import census runs against what a
# consumer installs.
race-free-threaded runs="3":
    UV_PROJECT_ENVIRONMENT=build/venv-ft uv sync --quiet --frozen --python cpython-3.14.10+freethreaded --no-default-groups --group race --extra judge
    EFFECTIVE_SKIP_PG=1 PYTHON_GIL=0 build/venv-ft/bin/python scripts/gil_free_pytest.py tests/test_core_install.py -q --no-cov -p no:cacheprovider
    for n in $(seq 1 {{runs}}); do PYTHON_GIL=0 PSYCOPG_IMPL=python DATABASE_URL="{{PG_URL}}" build/venv-ft/bin/python scripts/gil_free_pytest.py tests/test_race_admission.py tests/test_race_durable.py tests/test_race.py tests/test_race_deadline.py tests/test_race_shapes.py tests/test_watched_descent.py tests/test_hedge.py tests/test_settle.py tests/test_choice.py tests/test_race_publish_seal.py -q --no-cov -p no:cacheprovider || exit 1; done

# --- database ---

# Apply the ledger and root-scope migrations to DATABASE_URL
migrate:
    DATABASE_URL="{{DATABASE_URL}}" uv run python -m effective.migrate

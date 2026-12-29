set shell := ["bash", "-euo", "pipefail", "-c"]

python := if path_exists(".venv/bin/python") == "true" { ".venv/bin/python" } else { env_var_or_default("ODY_PYTHON", "python3") }
profile := env_var_or_default("ODY_PROFILE", "balanced")

default:
    @just --list

setup:
    uv sync --all-extras --dev

doctor:
    {{python}} -m ody_runtime --profile {{profile}} doctor

migrate:
    {{python}} -m ody_runtime --profile {{profile}} migrate

import-snapshot source_db:
    {{python}} -m ody_runtime --profile {{profile}} import-snapshot --source-db {{source_db}}

import-full-archive source_db:
    {{python}} -m ody_runtime --profile {{profile}} import-full-archive --source-db {{source_db}}

export-git-archive output_dir:
    {{python}} -m ody_runtime --profile {{profile}} export-git-archive --output-dir {{output_dir}}

capture-thread thread_id:
    {{python}} -m ody_runtime --profile {{profile}} capture-thread --thread-id {{thread_id}}

discover:
    {{python}} -m ody_runtime --profile {{profile}} discover

worker kind="crawl" procs="1" drain="false":
    {{python}} -m ody_runtime --profile {{profile}} worker --kind {{kind}} --procs {{procs}} {{ if drain == "true" { "--drain" } else { "" } }}

writer:
    {{python}} -m ody_runtime --profile {{profile}} writer

ratelimit-daemon:
    {{python}} -m ody_runtime --profile {{profile}} ratelimit-daemon

export-delta output since_seq="0":
    {{python}} -m ody_runtime --profile {{profile}} export-delta --since-seq {{since_seq}} --output {{output}}

replay-delta input:
    {{python}} -m ody_runtime --profile {{profile}} replay-delta --input {{input}}

push-d1:
    {{python}} -m ody_runtime --profile {{profile}} push-d1

export-data output scope="all":
    {{python}} -m ody_runtime --profile {{profile}} export-data --output {{output}} --scope {{scope}}

import-data input mode="merge":
    {{python}} -m ody_runtime --profile {{profile}} import-data --input {{input}} --mode {{mode}}

reindex-fts:
    {{python}} -m ody_runtime --profile {{profile}} reindex-fts

serve host="127.0.0.1" port="8765" workers="1":
    {{python}} -m ody_runtime --profile {{profile}} serve --host {{host}} --port {{port}} --workers {{workers}}

export-openapi output="contracts/api.openapi.json":
    {{python}} -m ody_runtime export-openapi --output {{output}}

check-edge:
    node --check edge/cf_worker/src/helpers.js && node --check edge/cf_worker/src/alerts.js && node --check edge/cf_worker/src/mirror.js && node --check edge/cf_worker/src/sync.js && node --check edge/cf_worker/src/index.js && node --test tests/unit/test_edge_worker.mjs

web-build:
    cd webpage && npm run build

lint:
    .venv/bin/ruff check src/ody_core src/ody_adapters src/ody_runtime tests/unit tests/contract tests/integration

test:
    {{python}} -m pytest -v

check-boundaries:
    {{python}} -m pytest tests/unit/test_arch_boundaries.py -v

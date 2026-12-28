set shell := ["bash", "-euo", "pipefail", "-c"]

python := env_var_or_default("ODY_PYTHON", "python3")
profile := env_var_or_default("ODY_PROFILE", "balanced")

default:
    @just --list

doctor:
    PYTHONPATH=src {{python}} -m ody_runtime --profile {{profile}} doctor

migrate:
    PYTHONPATH=src {{python}} -m ody_runtime --profile {{profile}} migrate

import-snapshot source_db:
    PYTHONPATH=src {{python}} -m ody_runtime --profile {{profile}} import-snapshot --source-db {{source_db}}

discover:
    PYTHONPATH=src {{python}} -m ody_runtime --profile {{profile}} discover

worker kind="crawl" procs="1" drain="false":
    PYTHONPATH=src {{python}} -m ody_runtime --profile {{profile}} worker --kind {{kind}} --procs {{procs}} {{ if drain == "true" { "--drain" } else { "" } }}

writer:
    PYTHONPATH=src {{python}} -m ody_runtime --profile {{profile}} writer

ratelimit-daemon:
    PYTHONPATH=src {{python}} -m ody_runtime --profile {{profile}} ratelimit-daemon

export-delta output since_seq="0":
    PYTHONPATH=src {{python}} -m ody_runtime --profile {{profile}} export-delta --since-seq {{since_seq}} --output {{output}}

replay-delta input:
    PYTHONPATH=src {{python}} -m ody_runtime --profile {{profile}} replay-delta --input {{input}}

reindex-fts:
    PYTHONPATH=src {{python}} -m ody_runtime --profile {{profile}} reindex-fts

serve host="127.0.0.1" port="8765" workers="1":
    PYTHONPATH=src {{python}} -m ody_runtime --profile {{profile}} serve --host {{host}} --port {{port}} --workers {{workers}}

export-openapi output="contracts/api.openapi.json":
    PYTHONPATH=src {{python}} -m ody_runtime export-openapi --output {{output}}

test:
    PYTHONPATH=src {{python}} -m unittest discover -s tests -t . -v

check-boundaries:
    PYTHONPATH=src {{python}} -m unittest tests.unit.test_arch_boundaries -v

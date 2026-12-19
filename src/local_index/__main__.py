"""CLI entrypoint for offline read-only local index mode.

Usage:
  ODY_DATA_ROOT=/path/to/external-data python -m src.local_index info
  ODY_DATA_ROOT=/path/to/external-data python -m src.local_index serve --port 8765
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

_SRC_DIR = str(Path(__file__).resolve().parents[1])
if _SRC_DIR not in sys.path:
    sys.path.insert(0, _SRC_DIR)

from local_index.repository import LocalIndexRepository
from local_index.server import create_server
from shared.paths import get_data_root, get_db_path


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Odysseia offline read-only local index")
    sub = parser.add_subparsers(dest="cmd", required=True)

    sub.add_parser("info", help="Print resolved external paths and DB health")

    serve_p = sub.add_parser("serve", help="Start local read-only HTTP server")
    serve_p.add_argument("--host", default="127.0.0.1", help="Bind host (default 127.0.0.1)")
    serve_p.add_argument("--port", type=int, default=8765, help="Bind port (default 8765)")

    args = parser.parse_args(argv)
    data_root = get_data_root()
    db_path = get_db_path()
    repo = LocalIndexRepository(db_path=db_path, data_root=data_root)

    if args.cmd == "info":
        payload = {
            "data_root": str(data_root),
            "db_path": str(db_path),
            **repo.health(),
        }
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return 0

    server = create_server(repo, host=args.host, port=args.port)
    print(f"Odysseia local index listening at http://{args.host}:{args.port} (read-only, no bot)")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

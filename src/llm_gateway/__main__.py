import argparse
from pathlib import Path

import uvicorn

from .app import create_app
from .config import ConfigurationError, load_config


def main() -> None:
    parser = argparse.ArgumentParser(description="Run the local model gateway.")
    parser.add_argument("--config", required=True, type=Path)
    parser.add_argument("--host", default="localhost")
    parser.add_argument("--port", default=8000, type=int)
    args = parser.parse_args()
    try:
        config = load_config(args.config)
    except ConfigurationError as error:
        parser.error(str(error))
    uvicorn.run(
        create_app(config),
        host=args.host,
        port=args.port,
        workers=1,
        access_log=False,
        proxy_headers=False,
    )


if __name__ == "__main__":
    main()

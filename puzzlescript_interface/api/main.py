import os
from pathlib import Path
import sys

if __package__ in {None, ""}:
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from puzzlescript_interface.api.app import app


if __name__ == "__main__":
    import uvicorn

    # All interfaces by default: agent containers reach a host-run service via host.docker.internal.
    # The service has no authentication; ARC_PROXY_HOST=127.0.0.1 keeps it on this machine only.
    host = os.getenv("ARC_PROXY_HOST", "0.0.0.0")
    uvicorn.run(app, host=host, port=int(os.getenv("ARC_PROXY_PORT", "8000")))

import os
from pathlib import Path
from threading import Thread
from time import sleep

import uvicorn
from filelock import FileLock


def main():
    data = Path(os.environ["SAHELGEO_DATA"])
    with FileLock(str(data / "windows-launcher.lock"), timeout=0):
        stop = data / "stop.request"
        stop.unlink(missing_ok=True)
        server = uvicorn.Server(uvicorn.Config("sahelgeo.api:app", host="127.0.0.1", port=8092,
                                               timeout_graceful_shutdown=10))

        def monitor():
            while not stop.exists():
                sleep(.25)
            server.should_exit = True

        Thread(target=monitor, daemon=True).start()
        try:
            server.run()
        finally:
            stop.unlink(missing_ok=True)


if __name__ == "__main__":
    main()


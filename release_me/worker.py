"""The program a scan's own computer runs: ``python -m release_me.worker``.

It does the one scan named by ``RELEASE_ME_SCAN_ID``, from the order in that job's folder, and stops. It works on its
own disk and copies the results back, and it opens no database. A Cloud Run job must exit with 0 when its work
succeeded and with another code when it did not (https://docs.cloud.google.com/run/docs/container-contract).
"""

from __future__ import annotations

import logging
import os
import sys
import tempfile
from collections.abc import Callable
from pathlib import Path

from . import work_order
from .cloud_run import SCAN_ID_ENV
from .config import Settings
from .providers import get_provider_set
from .providers.base import ProviderSet
from .storage import job_folder

log = logging.getLogger("release_me.worker")


def main(scan_id: str | None = None,
         build: Callable[[str, Path | None, str], ProviderSet] = get_provider_set) -> int:
    settings = Settings.from_env()
    folder = job_folder(settings.jobs_dir, scan_id or os.environ.get(SCAN_ID_ENV, ""))
    try:
        order = work_order.read(folder)
        providers = build(order.provider_set, settings.face_model_dir, order.music_vendor)
        with tempfile.TemporaryDirectory(prefix="scan-") as work:
            work_order.run(folder, providers, Path(work))
    except Exception:  # noqa: BLE001 - the process boundary: the detail goes to the log
        log.exception("scan of %s failed", folder.name)
        if folder.is_dir():  # without it there is nobody to tell
            (folder / work_order.FAILED_FILE).touch()
        return 1
    return 0


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s %(message)s")
    sys.exit(main())

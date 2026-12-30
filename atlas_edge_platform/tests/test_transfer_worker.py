import asyncio

import pytest
from atlas_edge.transfer_worker import LEGACY_DISABLED, TransferWorker, main


def test_worker_run_once_fails_closed_before_any_transfer():
    worker = TransferWorker()
    with pytest.raises(RuntimeError, match=LEGACY_DISABLED):
        asyncio.run(worker.run_once())


def test_worker_run_fails_closed_before_polling():
    worker = TransferWorker()
    with pytest.raises(RuntimeError, match=LEGACY_DISABLED):
        asyncio.run(worker.run())


def test_worker_cli_is_disabled():
    with pytest.raises(SystemExit, match=LEGACY_DISABLED):
        main()

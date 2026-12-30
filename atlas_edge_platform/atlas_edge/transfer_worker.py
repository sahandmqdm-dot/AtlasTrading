"""Deprecated destructive transfer worker; retained only for a clear fail-closed error."""


LEGACY_DISABLED = (
    "legacy_transfer_worker_disabled_use_source_retained_incremental_exporter"
)


class TransferWorker:
    def __init__(self, *args, **kwargs):
        pass

    async def run_once(self):
        raise RuntimeError(LEGACY_DISABLED)

    async def run(self):
        raise RuntimeError(LEGACY_DISABLED)


def main():
    raise SystemExit(LEGACY_DISABLED)


if __name__ == "__main__":
    main()

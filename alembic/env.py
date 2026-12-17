
async def _run_async_migrations() -> None:
    log = __import__("logging").getLogger("alembic.runtime.migration")

    print("[DB] Creating async engine...", flush=True)

    connectable = create_async_engine(
        _url(),
        poolclass=pool.NullPool,
        connect_args={
            "timeout": 15,
            "command_timeout": 60,
        },
    )

    try:
        print("[DB] Connecting to PostgreSQL...", flush=True)

        async with connectable.connect() as connection:
            print("[DB] Connected. Starting migrations...", flush=True)

            await connection.run_sync(_run_sync_migrations)

            print("[DB] Migration execution completed.", flush=True)

    finally:
        await connectable.dispose()
        print("[DB] Engine disposed.", flush=True)

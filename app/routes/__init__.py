from fastapi import FastAPI


def register_routes(app: FastAPI) -> None:
    from app.routes import system  # noqa: PLC0415

    app.include_router(system.router)
    settings = app.state.settings
    if settings.dev_auth_enabled and not settings.is_production:
        from app.routes import devauth  # noqa: PLC0415

        app.include_router(devauth.router)
    for name in (
        "today",
        "habits",
        "settings",
        "goals",
        "challenges",
        "dashboard",
        "calendar",
        "analytics",
        "review",
        "seasons",
        "exports",
        "help",
    ):
        try:
            mod = __import__(f"app.routes.{name}", fromlist=["router"])
        except ModuleNotFoundError:  # pragma: no cover - grows with the build
            continue
        app.include_router(mod.router)

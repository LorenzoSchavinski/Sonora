from types import SimpleNamespace

from app.catalog.search import providers


def test_enabled_providers_keeps_configured_order_and_drops_unknown_names(monkeypatch):
    monkeypatch.setattr(
        providers,
        "get_settings",
        lambda: SimpleNamespace(CATALOG_PROVIDERS=" Spotify, tidal,deezer ,,ITUNES"),
    )

    assert providers.enabled_providers() == ["spotify", "deezer", "itunes"]

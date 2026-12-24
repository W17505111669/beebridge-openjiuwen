"""Routing hooks for existing synthetic page doubles without an actual browser."""
from types import SimpleNamespace


def routed_page(page):
    async def listen(*args):
        pass

    async def attach(owned):
        assert owned is page
        return SimpleNamespace(on=lambda *_: None, send=listen)

    page.route = listen
    page.context = SimpleNamespace(service_workers=[], pages=[page], route=listen, new_cdp_session=attach)
    return page

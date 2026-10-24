"""Regression guard: nessuna rotta statica deve essere shadowata da una
rotta dinamica registrata prima.

FastAPI/Starlette usa il primo match: `/delivery-items/api/{iid}` registrata
prima di `/delivery-items/api/search` cattura "search" e restituisce 422.
Il test percorre l'albero dei router inclusi nell'app e fallisce se una rotta
statica (senza `{...}`) viene intercettata da una dinamica precedente.
"""
from fastapi.routing import APIRoute
from starlette.routing import Match

from app.main import app


def _iter_api_routes(router):
    for route in router.routes:
        nested = getattr(route, "original_router", None)
        if nested is not None:
            yield from _iter_api_routes(nested)
        elif isinstance(route, APIRoute):
            yield route


def test_no_static_route_is_shadowed_by_earlier_dynamic_route():
    routes = list(_iter_api_routes(app.router))
    problems = []
    for i, route in enumerate(routes):
        if "{" in route.path:
            continue  # solo le rotte statiche possono essere shadowate
        for method in set(route.methods or ()):
            for earlier in routes[:i]:
                if "{" not in earlier.path:
                    continue
                match, _ = earlier.matches({
                    "type": "http",
                    "path": route.path,
                    "method": method,
                })
                if match == Match.FULL:
                    problems.append(
                        f"{method} {route.path} è intercettata da "
                        f"{earlier.path} (registrata prima)"
                    )
                    break
            else:
                continue
            break

    assert not problems, "Rotte statiche shadowate:\n" + "\n".join(problems)

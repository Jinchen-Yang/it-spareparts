"""Guard the actual HTTP registration order, including routes hidden from OpenAPI."""

from starlette.routing import Route

from app.main import app, settings


def _conflicts(routes):
    earlier = {}
    for route in routes:
        for method in sorted(route.methods):
            previous = earlier.setdefault(method, [])
            for first in previous:
                if first.path == route.path:
                    yield f"duplicate {method} {route.path}"
                elif first.path_regex.fullmatch(route.path):
                    # A plain {id} accepts any segment before FastAPI validates
                    # its annotation, including a literal or another {name}.
                    yield f"{method} {first.path} shadows {route.path}"
            previous.append(route)


def test_registered_http_routes_are_unique_and_reachable():
    routes = [r for r in app.routes if isinstance(r, Route)]
    registered = {(m, r.path) for r in routes for m in r.methods}
    # Ensure the included routers were actually inspected.
    prefix = settings.api_prefix
    assert ("GET", f"{prefix}/maintenance/projects/stable/operations") in registered
    assert ("POST", f"{prefix}/maintenance/site-issues/manual/preview") in registered
    errors = list(_conflicts(routes))
    assert not errors, errors


def test_conflicts_distinguish_order_methods_and_path_converters():
    def post(path):
        return Route(path, lambda request: None, methods=["POST"])

    dynamic = post("/{issue_id}/preview")
    literal = post("/manual/preview")
    other_method = Route("/manual/preview", lambda request: None, methods=["GET"])
    assert list(_conflicts([dynamic, literal, other_method])) == [
        "POST /{issue_id}/preview shadows /manual/preview",
    ]
    assert list(_conflicts([literal, literal])) == ["duplicate POST /manual/preview"]
    assert list(_conflicts([dynamic, post("/{other_id}/preview")])) == [
        "POST /{issue_id}/preview shadows /{other_id}/preview",
    ]
    assert list(_conflicts([literal, dynamic, other_method])) == []
    assert list(_conflicts([post("/{issue_id:int}/preview"), literal])) == []

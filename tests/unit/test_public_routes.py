"""What is reachable without login lives in one place.

A route for someone who has no login (``@public_endpoint``) is the riskiest
code of the API, so it is kept where a reviewer cannot miss it: in
``routes/public/``, under the ``/public/`` prefix. These tests read the
application's URL map and hold the three together, so a public route cannot
land anywhere else, and nothing else can land there.
"""

import pkgutil

import routes.public
from mobile import app

PUBLIC_PACKAGE = "routes.public."


def _routes():
    """(rule, view function) of every route the application serves"""
    return [
        (rule.rule, app.view_functions[rule.endpoint])
        for rule in app.url_map.iter_rules()
    ]


def _in_public_folder(view) -> bool:
    """Whether the view is defined in routes/public/"""
    return view.__module__.startswith(PUBLIC_PACKAGE)


def _is_public_endpoint(view) -> bool:
    """Whether the view is wrapped by @public_endpoint"""
    return getattr(view, "is_public_endpoint", False) is True


def test_every_route_in_the_public_folder_is_a_public_endpoint_under_public():
    """A route in routes/public/ uses @public_endpoint and the /public/ prefix"""
    wrong = [
        rule
        for rule, view in _routes()
        if _in_public_folder(view)
        and not (_is_public_endpoint(view) and rule.startswith("/public/"))
    ]

    assert wrong == []


def test_every_public_endpoint_lives_in_the_public_folder():
    """@public_endpoint is used only in routes/public/"""
    wrong = [
        rule
        for rule, view in _routes()
        if _is_public_endpoint(view) and not _in_public_folder(view)
    ]

    assert wrong == []


def test_every_public_path_is_served_from_the_public_folder():
    """Nothing outside routes/public/ answers under /public/"""
    wrong = [
        rule
        for rule, view in _routes()
        if rule.startswith("/public/") and not _in_public_folder(view)
    ]

    assert wrong == []


def test_every_module_of_the_public_folder_is_served():
    """A file in routes/public/ whose blueprint is not registered is caught"""
    modules = {
        f"{PUBLIC_PACKAGE}{module.name}"
        for module in pkgutil.iter_modules(routes.public.__path__)
    }
    served = {view.__module__ for _, view in _routes() if _in_public_folder(view)}

    assert modules - served == set()


def test_the_known_public_routes_are_there():
    """The public pages the frontend links to keep answering where they did"""
    rules = {rule for rule, _ in _routes()}

    assert {
        "/public/certificate/<string:code>",
        "/public/getname-validation/plan",
        "/public/getname-validation/auth-token",
        "/public/getname-validation/result",
        "/public/segment-draft/load",
        "/public/segment-draft/save",
    } <= rules

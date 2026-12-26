from application.factory import create_app


def test_create_app_builds_gateway_without_scheduler_wiring():
    app = create_app()
    assert app is not None
    rules = {rule.rule for rule in app.url_map.iter_rules()}
    assert "/health/live" in rules
    assert "/cnbeta" in rules

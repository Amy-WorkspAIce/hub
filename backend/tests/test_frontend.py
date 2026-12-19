"""Every page address serves the app (so a refresh stays on the page); unknown API paths 404."""

from fastapi.testclient import TestClient

from app.config import Settings
from app.docker import Docker
from app.main import create_app
from tests.fakes import FakeDocker


def test_page_urls_serve_the_app_but_unknown_api_paths_dont(tmp_path):
    static = tmp_path / "static"
    static.mkdir()
    (static / "index.html").write_text("<html>app</html>")
    settings = Settings(
        data_dir=tmp_path, api_key="test-key", static_dir=static, update_check_hours=0
    )
    with TestClient(
        create_app(settings, docker=Docker("tcp://docker:2375", transport=FakeDocker().transport()))
    ) as c:
        for path in ("/", "/users", "/service-accounts", "/settings", "/account"):
            r = c.get(path)
            assert r.status_code == 200 and r.text == "<html>app</html>", path
        for path in ("/api/nope", "/api/nope/deeper"):
            r = c.get(path)
            assert r.status_code == 404 and "<html>" not in r.text, path

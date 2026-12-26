"""The hevy2garmin child entry point and its fix for the Garmin workout listing."""

from __future__ import annotations

import base64
import json
import sys

import pytest
import requests
from garmin_auth.storage import FileTokenStore
from garminconnect.client import Client
from hevy2garmin import garmin, sync

from gh_sync import h2g_child
from gh_sync.config import hevy2garmin_command

UPSTREAM_LIST_WORKOUTS = garmin.list_workouts


class _Session:
    """Stands in for garminconnect's client, which refuses a query string in the path."""

    def __init__(self, body):
        self.body = body
        self.calls = []

    def request(self, method, domain, path, **kwargs):
        if "?" in path:
            raise ValueError(f"Invalid API path: {path!r}")
        self.calls.append((method, path, kwargs))
        return self.body


class _Garmin:
    def __init__(self, body):
        self.client = _Session(body)


@pytest.fixture(autouse=True)
def no_rate_limit_sleep(monkeypatch):
    monkeypatch.setattr("time.sleep", lambda seconds: None)


@pytest.fixture
def patched(monkeypatch):
    """h2g_child's patches, with the upstream functions put back afterwards."""
    monkeypatch.setattr(garmin, "list_workouts", garmin.list_workouts)
    monkeypatch.setattr(sync, "list_workouts", sync.list_workouts)
    monkeypatch.setattr(FileTokenStore, "delete", FileTokenStore.delete)
    h2g_child.patch()


def test_upstream_listing_still_needs_the_fix():
    # Once this fails, hevy2garmin lists workouts correctly itself and h2g_child can go.
    with pytest.raises(ValueError, match="Invalid API path"):
        UPSTREAM_LIST_WORKOUTS(_Garmin([]), limit=999)


def test_listing_sends_the_query_as_params():
    client = _Garmin([{"workoutId": 1}])
    assert h2g_child.list_workouts(client, limit=999) == [{"workoutId": 1}]
    assert client.client.calls == [
        (
            "GET",
            "/workout-service/workouts",
            {"params": {"start": 1, "limit": 999, "myWorkoutsOnly": "true"}},
        )
    ]


def test_listing_that_is_not_a_list_is_unknown_not_empty():
    with pytest.raises(RuntimeError, match="not a list"):
        h2g_child.list_workouts(_Garmin({"message": "error"}))


def test_patch_also_replaces_the_name_sync_imported(patched):
    assert garmin.list_workouts is h2g_child.list_workouts
    assert sync.list_workouts is h2g_child.list_workouts


def _jwt(claims):
    parts = ({"alg": "RS256"}, claims)
    encoded = [base64.urlsafe_b64encode(json.dumps(p).encode()).decode().rstrip("=") for p in parts]
    return ".".join([*encoded, "signature"])


def _no_network(*args, **kwargs):
    raise requests.ConnectionError("Name or service not known")


def _respond(status):
    def respond(*args, **kwargs):
        response = requests.Response()
        response.status_code = status
        response._content = b"{}"
        return response

    return respond


class TestSignInSurvivesAFailedRun:
    """The token file is the only sign-in there is: nothing here can answer an MFA prompt."""

    @pytest.fixture
    def token_file(self, tmp_path, monkeypatch, patched):
        monkeypatch.delenv("DATABASE_URL", raising=False)
        path = tmp_path / "tokens" / "garmin_tokens.json"
        path.parent.mkdir()
        # Expired access token, as after any few hours without a sync.
        expired = _jwt({"exp": 1, "client_id": "test"})
        path.write_text(
            json.dumps(
                {"di_token": expired, "di_refresh_token": "refresh", "di_client_id": "test"}
            ),
            encoding="utf-8",
        )
        return path

    @pytest.mark.parametrize(
        ("api", "token_endpoint"),
        [
            pytest.param(_no_network, _no_network, id="network down"),
            pytest.param(_respond(401), _no_network, id="token endpoint unreachable"),
            pytest.param(_respond(401), _respond(429), id="token endpoint rate limited"),
            pytest.param(_respond(401), _respond(503), id="token endpoint failing"),
        ],
    )
    def test_tokens_are_kept(self, token_file, monkeypatch, api, token_endpoint):
        before = json.loads(token_file.read_text(encoding="utf-8"))
        monkeypatch.setattr(requests.Session, "request", api)
        monkeypatch.setattr(Client, "_http_post", token_endpoint)

        with pytest.raises(Exception, match="No cached tokens"):
            garmin.get_client(token_dir=str(token_file.parent))

        assert token_file.exists(), "the only Garmin sign-in was deleted"
        assert json.loads(token_file.read_text(encoding="utf-8")) == before


def test_main_patches_before_handing_over_to_hevy2garmin(monkeypatch):
    seen = []
    monkeypatch.setattr(h2g_child, "patch", lambda: seen.append("patch"))
    monkeypatch.setattr(
        h2g_child.runpy, "run_module", lambda name, **kwargs: seen.append((name, kwargs))
    )
    h2g_child.main()
    assert seen == ["patch", ("hevy2garmin.cli", {"run_name": "__main__", "alter_sys": True})]


def test_child_process_starts_through_the_fix():
    assert hevy2garmin_command() == [sys.executable, "-m", "gh_sync.h2g_child"]

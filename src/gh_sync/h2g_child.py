"""Entry point for the hevy2garmin child process.

hevy2garmin 0.12.0 lists Garmin workouts with the query string inside the URL
path, and garminconnect 0.3.17 rejects that path as invalid. Every routine sync
then logged "Could not list Garmin workouts" and deduplicated against its local
database alone, so a reset database would create every routine on Garmin again.

garmin-auth 0.3.0, which signs hevy2garmin in, deletes the Garmin token file as
soon as a sign-in with it is rejected, counting on the password to make a new
one. The child never gets the password, and one bad moment on Garmin's token
endpoint is enough to look like a rejection, so the deletion turned a passing
failure into a sync that stayed down until someone signed in by hand.

This module fixes both and then runs the hevy2garmin CLI unchanged, still as a
child process.
"""

from __future__ import annotations

import logging
import runpy
import time
from typing import Any

logger = logging.getLogger("gh_sync.h2g_child")


def list_workouts(client: Any, limit: int = 100) -> list[dict]:
    """hevy2garmin's ``list_workouts`` with the query passed as request params."""
    time.sleep(1.0)  # hevy2garmin's own manual rate limit
    resp = client.client.request(
        "GET",
        "connectapi",
        "/workout-service/workouts",
        params={"start": 1, "limit": limit, "myWorkoutsOnly": "true"},
    )
    data = resp.json() if hasattr(resp, "json") else resp
    # An error envelope must not read as an empty library, or reconciliation
    # would treat every synced routine as deleted on Garmin.
    if not isinstance(data, list):
        raise RuntimeError(
            f"Garmin workout listing returned a {type(data).__name__}, not a list; "
            "treating as unknown rather than empty"
        )
    return data


def keep_tokens(store: Any) -> None:
    """garmin-auth's ``FileTokenStore.delete``, which must not delete here.

    Tokens that really are dead do no harm: ``garmin_client.resume`` reports
    them, and ``login`` replaces them.
    """
    logger.warning("Garmin did not accept the saved sign-in; keeping it for the next run")


def patch() -> None:
    from garmin_auth.storage import FileTokenStore
    from hevy2garmin import garmin, sync

    garmin.list_workouts = list_workouts
    # sync.py imported the function by name, so its reference is replaced too.
    sync.list_workouts = list_workouts
    FileTokenStore.delete = keep_tokens


def main() -> None:
    patch()
    runpy.run_module("hevy2garmin.cli", run_name="__main__", alter_sys=True)


if __name__ == "__main__":
    main()

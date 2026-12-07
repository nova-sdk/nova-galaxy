"""Tests for tolerating brief Galaxy outages."""

from typing import Any, List, Optional, cast
from unittest.mock import MagicMock

import pytest
from bioblend import ConnectionError as BioblendConnectionError
from nova.common.job import WorkState

from nova.galaxy.job import Job, is_transient_error


@pytest.fixture
def job() -> Job:
    """A job whose data store and Galaxy client are stubbed out."""
    store = MagicMock()
    job = Job("test_tool", store)
    job.id = "abc123"

    # We want to fail as fast as possible here. :-)
    job.transient_error_grace_period = 0.05
    job.transient_error_retry_interval = 0.0

    return job


def galaxy_jobs(job: Job) -> MagicMock:
    """The mocked bioblend jobs client."""
    return cast(MagicMock, job.galaxy_instance.jobs)


@pytest.mark.parametrize(
    "error",
    [
        BioblendConnectionError("Unexpected HTTP status code: 404", status_code=404),
        BioblendConnectionError("Unexpected HTTP status code: 403", status_code=403),
    ],
)
def test_real_errors_are_not_transient(error: Exception) -> None:
    """A non-transient error must not be retried."""
    assert not is_transient_error(error)


def test_gives_up_once_galaxy_stays_unreachable(job: Job) -> None:
    """A sustained outage must terminate rather than retry forever."""

    def always_down() -> None:
        raise BioblendConnectionError("Unexpected HTTP status code: 502", status_code=502)

    with pytest.raises(BioblendConnectionError):
        job._call_with_retries(always_down, "doomed call")


def test_a_brief_outage_does_not_fail_the_job(job: Job) -> None:
    """A 502 on one poll must not leave a healthy job looking like it errored."""
    calls: List[int] = []

    def wait_for_job(*args: Any, **kwargs: Any) -> dict:
        calls.append(1)
        if len(calls) == 1:
            raise BioblendConnectionError("Unexpected HTTP status code: 502", status_code=502)
        return {"state": "ok"}

    galaxy_jobs(job).wait_for_job.side_effect = wait_for_job
    job.submit = MagicMock()  # type: ignore

    job._run_and_wait(None)

    assert len(calls) == 2
    assert job.status.state == WorkState.FINISHED


def test_submission_failures_are_not_retried(job: Job) -> None:
    """A POST is not safe to repeat: retrying could launch the tool twice."""
    attempts: List[int] = []

    def submit(params: Optional[Any]) -> None:
        attempts.append(1)
        raise BioblendConnectionError("Unexpected HTTP status code: 504", status_code=504)

    job.submit = submit  # type: ignore

    job._run_and_wait(None)

    assert len(attempts) == 1
    assert job.status.state == WorkState.ERROR
    assert job.status.details["transient"] is True

"""
Smoke test for the production Docker image.

Builds the image from the repository's dockerfile and verifies that the
container starts with a minimal configuration and writes its health file.
"""

import os
import shutil
import subprocess
import time
import uuid
from pathlib import Path

import pytest

pytestmark = [
    pytest.mark.docker,
    pytest.mark.integration,
    pytest.mark.slow,
    pytest.mark.docker_image,
]

REPO_ROOT = Path(__file__).resolve().parents[2]
CONFIG_PATH = Path(__file__).with_name("config.minimal.json")
HEALTH_PATH = "/app/health"
STARTUP_TIMEOUT = 90.0


def _docker(args: list[str], *, check: bool = True, timeout: float = 600):
    return subprocess.run(
        ["docker", *args],
        check=check,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
    )


@pytest.fixture(scope="module")
def docker_image():
    """Build the production image unless ENCODAPY_DOCKER_IMAGE is provided."""
    if shutil.which("docker") is None:
        pytest.skip("Docker CLI is not available")

    image = os.environ.get("ENCODAPY_DOCKER_IMAGE")
    if image:
        yield image
        return

    image = f"encodapy:smoke-{uuid.uuid4().hex[:8]}"
    dockerfile = next(
        (
            path
            for path in REPO_ROOT.iterdir()
            if path.is_file() and path.name.lower() == "dockerfile"
        ),
        None,
    )
    assert dockerfile is not None, "No Dockerfile found in the repository root"
    result = _docker(
        [
            "build",
            "--file",
            str(dockerfile),
            "--target",
            "production",
            "--tag",
            image,
            str(REPO_ROOT),
        ],
        check=False,
        timeout=900,
    )
    if result.returncode != 0:
        pytest.fail(
            f"Docker build failed:\nSTDOUT:\n{result.stdout}\nSTDERR:\n{result.stderr}"
        )

    try:
        yield image
    finally:
        _docker(["image", "rm", "--force", image], check=False)


def test_production_image_builds_and_starts(docker_image: str):
    """Start the production image with a minimal config and wait for health."""
    container_name = f"encodapy-smoke-{uuid.uuid4().hex[:8]}"
    run_result = _docker(
        [
            "run",
            "--detach",
            "--rm",
            "--name",
            container_name,
            "--volume",
            f"{CONFIG_PATH}:/app/config.json:ro",
            docker_image,
        ],
        check=False,
    )
    if run_result.returncode != 0:
        pytest.fail(
            f"Container could not be started:\n"
            f"STDOUT:\n{run_result.stdout}\nSTDERR:\n{run_result.stderr}"
        )

    try:
        deadline = time.monotonic() + STARTUP_TIMEOUT
        while time.monotonic() < deadline:
            state = _docker(
                ["inspect", "--format", "{{.State.Running}}", container_name],
                check=False,
            )
            if state.returncode != 0 or state.stdout.strip() != "true":
                logs = _docker(["logs", container_name], check=False)
                pytest.fail(
                    f"Container exited before becoming ready:\n"
                    f"STDOUT:\n{logs.stdout}\nSTDERR:\n{logs.stderr}"
                )

            health_file = _docker(
                ["exec", container_name, "test", "-f", HEALTH_PATH],
                check=False,
            )
            if health_file.returncode == 0:
                health_content = _docker(
                    ["exec", container_name, "cat", HEALTH_PATH], check=True
                )
                assert health_content.stdout.strip() == "OK"
                return

            time.sleep(1.0)

        logs = _docker(["logs", container_name], check=False)
        pytest.fail(
            f"Container did not write {HEALTH_PATH} within "
            f"{STARTUP_TIMEOUT:.0f}s:\nSTDOUT:\n{logs.stdout}\nSTDERR:\n{logs.stderr}"
        )
    finally:
        _docker(["rm", "--force", container_name], check=False)

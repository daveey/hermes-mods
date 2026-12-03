import pytest


@pytest.fixture(autouse=True, scope="session")
def isolate_control_plane():
    """The suite runner strips inherited CP settings before pytest starts."""
    with pytest.MonkeyPatch.context() as env:
        env.setenv("HERMES_CONTROL_PLANE_URL", "http://127.0.0.1:1")
        env.setenv("HERMES_AURORA_CP_URL", "http://127.0.0.1:1")
        yield

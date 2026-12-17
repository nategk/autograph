import os, subprocess, sys
import pytest

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


@pytest.fixture
def env(tmp_path):
    """An isolated Autograph: data folder, state, share and config all under tmp_path."""
    data = tmp_path / "data"; data.mkdir()
    e = {k: v for k, v in os.environ.items() if not k.startswith("AUTOGRAPH_")}
    e.update(AUTOGRAPH_DIR=str(data), AUTOGRAPH_STATE=str(tmp_path / "state"), AUTOGRAPH_SHARE=str(tmp_path / "share"),
             AUTOGRAPH_CONFIG=str(tmp_path / "config"), PYTHONPATH=REPO)
    return e


def ag(env, *args, check=True):
    """Run the autograph command the way a user would."""
    r = subprocess.run([sys.executable, "-m", "autograph.cli", *args], env=env, cwd=REPO, capture_output=True, text=True, timeout=120)
    if check and r.returncode != 0:
        raise AssertionError(f"autograph {' '.join(args)} failed ({r.returncode}):\n{r.stdout}\n{r.stderr}")
    return r

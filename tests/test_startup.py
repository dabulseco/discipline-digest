import subprocess
import sys


def test_starting_the_app_prints_no_socks_warning():
    """trafilatura warns about a proxy package that this app never uses."""
    done = subprocess.run(
        [sys.executable, "-W", "default", "-c", "import cybernews.extract"],
        capture_output=True,
        text=True,
    )
    assert done.returncode == 0, done.stderr
    assert "SOCKS" not in done.stderr

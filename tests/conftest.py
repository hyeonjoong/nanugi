import os
import subprocess

import pytest

ENV = {"GIT_AUTHOR_NAME": "T", "GIT_AUTHOR_EMAIL": "t@example.invalid", "GIT_COMMITTER_NAME": "T", "GIT_COMMITTER_EMAIL": "t@example.invalid", "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}


class Project:
    def __init__(self, path):
        self.path = path
        self.git("init", "-q", "-b", "main")

    def git(self, *args):
        cmd = ["git", "-c", "core.autocrlf=false", "-c", "commit.gpgsign=false", *args]
        return subprocess.run(cmd, cwd=self.path, env={**os.environ, **ENV}, check=True, capture_output=True, text=True, encoding="utf-8").stdout.strip()

    def save(self, subject, files):
        for name, text in files.items():
            f = self.path / name
            f.parent.mkdir(parents=True, exist_ok=True)
            f.write_text(text, encoding="utf-8", newline="\n")
        self.git("add", "-A")
        self.git("commit", "-q", "--allow-empty", "-m", subject)
        return self.git("rev-parse", "HEAD")


@pytest.fixture
def project(tmp_path):
    return Project(tmp_path)


@pytest.fixture
def shop(project):
    """cart and price change together in 3 of the 4 commits that change cart. The first commit does not count."""
    project.save("Start", {
        "shop/__init__.py": "", "shop/cart.py": "from shop.price import total_price\n\ndef add_item():\n    return total_price()\n",
        "shop/price.py": "def total_price():\n    return 0\n", "shop/mail.py": "def send_receipt():\n    pass\n",
        "tests/test_cart.py": "from shop.cart import add_item\n", "CHANGELOG.md": "# Changes\n", "docs/guide.md": "Guide\n",
    })
    for n in range(1, 4):
        project.save(f"Discount rule {n}", {"shop/cart.py": f"from shop.price import total_price\n\ndef add_item():\n    return total_price() + {n}\n", "shop/price.py": f"def total_price():\n    return {n}\n"})
    project.save("Cart limit", {"shop/cart.py": "from shop.price import total_price\n\ndef add_item():\n    return total_price()\n"})
    return project

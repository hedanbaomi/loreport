"""Keep the Docker build allowlist in sync with the application's COPY inputs."""

from pathlib import Path
import shlex
import unittest


ROOT = Path(__file__).resolve().parents[1]


class DockerContextTests(unittest.TestCase):
    def test_each_copy_source_is_explicitly_included(self):
        rules = (ROOT / ".dockerignore").read_text("utf-8").splitlines()
        self.assertEqual(rules[0], "*")
        sources = set()
        for line in (ROOT / "Dockerfile").read_text("utf-8").splitlines():
            if line.startswith("COPY "):
                sources.update(shlex.split(line)[1:-1])
        self.assertTrue(sources)
        for name in sorted(sources):
            with self.subTest(source=name):
                path = ROOT / name
                self.assertTrue(path.exists(), name)
                if path.is_dir():
                    self.assertIn(f"!{name}/**", rules)
                else:
                    self.assertIn(f"!{name}", rules)

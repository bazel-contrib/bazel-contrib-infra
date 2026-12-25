import base64
from contextlib import chdir, redirect_stdout
import hashlib
import io
import json
import os
from pathlib import Path
import subprocess
import tarfile
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
import zlib

import yaml

import bcr_pipeline as adapter


class PresubmitTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.checkout = Path(temp.name).resolve()
        (self.checkout / ".bcr").mkdir()
        self.module = self.checkout / "e2e/smoke"
        self.module.mkdir(parents=True)
        (self.module / "MODULE.bazel").touch()

    def write_config(self, config):
        (self.checkout / ".bcr/presubmit.yml").write_text(yaml.safe_dump(config), encoding="utf-8")

    def test_preserves_config_and_loads_imports_beside_presubmit(self):
        self.write_config({
            "buildifier": "8.5.1",
            "bcr_test_module": {
                "module_path": "e2e/smoke",
                "imports": ["other.yml"],
                "tasks": {"example": {"platform": "windows", "run_targets": ["//:check"]}},
            },
        })
        (self.checkout / ".bcr/other.yml").touch()
        upstream = Mock()

        def read_config(_, path):
            self.assertEqual(Path(path).parent, self.checkout / ".bcr")
            return yaml.safe_load(Path(path).read_text())

        upstream.load_config.side_effect = read_config
        workspace, config = adapter.load_project(upstream, self.checkout)
        self.assertEqual(workspace, self.module)
        self.assertEqual(config["buildifier"], "8.5.1")
        self.assertEqual(config["imports"], ["other.yml"])
        self.assertEqual(config["tasks"]["example"]["run_targets"], ["//:check"])
        self.assertNotIn("module_path", config)

    def test_native_bazelci_uses_the_original_config_and_repository_root(self):
        presubmit = self.checkout / ".bazelci/presubmit.yml"
        presubmit.parent.mkdir()
        presubmit.write_text("platforms: {windows: {test_targets: ['//:tests']}}", encoding="utf-8")
        task = {"test_targets": ["//:tests"]}
        upstream = SimpleNamespace(
            load_config=Mock(return_value={"tasks": {"windows": task}}),
            PLATFORMS={"windows": {}},
            runner_step=lambda **_: {"label": "Windows"},
        )
        upstream.print_project_pipeline = lambda *_: upstream.print_pipeline_steps([
            upstream.runner_step(platform="windows", task="windows"),
        ])
        output = io.StringIO()
        with chdir(self.checkout), redirect_stdout(output):
            adapter.generate(upstream, ".bazelci/presubmit.yml")
        upstream.load_config.assert_called_once_with(None, str(presubmit))
        step, = json.loads(output.getvalue())["steps"]
        job = json.loads(zlib.decompress(base64.b64decode(step["env"]["BCR_JOB"])))
        self.assertEqual(job["module"], ".")
        self.assertFalse(job["enable_bzlmod"])
        self.assertEqual(job["config"]["tasks"]["windows"], task)

    def test_rejects_registry_tasks_instead_of_running_in_checkout(self):
        self.write_config({
            "tasks": {"anonymous": {"test_targets": ["@module//..."]}},
            "bcr_test_module": {"module_path": "e2e/smoke"},
        })
        with self.assertRaisesRegex(ValueError, "Registry-only presubmit fields.*tasks"):
            adapter.load_project(Mock(), self.checkout)

    def test_bad_presubmit_has_an_actionable_error(self):
        self.write_config(None)
        with self.assertRaisesRegex(ValueError, "must contain a bcr_test_module mapping"):
            adapter.load_project(Mock(), self.checkout)

    def test_workspace_boundary(self):
        with tempfile.TemporaryDirectory() as other_dir:
            (self.checkout / "outside").symlink_to(other_dir, target_is_directory=True)
            for path, message in [
                ("outside", "escapes"),
                (str(self.module), "checkout-relative"),
                ("missing", "does not exist"),
            ]:
                with self.subTest(path=path), self.assertRaisesRegex(ValueError, message):
                    adapter.workspace_path(self.checkout, path, self.checkout)
        self.assertEqual(adapter.workspace_path(self.checkout, "e2e/smoke", self.checkout), self.module)

    def test_enables_bzlmod_and_restores_the_task_workspace_rc(self):
        rc = self.module / ".bazelrc"
        for original in (None, b"common --announce_rc"):
            if original is not None:
                rc.write_bytes(original)
            with adapter.enable_bzlmod(self.module, self.checkout):
                self.assertEqual(rc.read_bytes(), (original or b"") + b"\ncommon --enable_bzlmod\n")
            if original is None:
                self.assertFalse(rc.exists())
            else:
                self.assertEqual(rc.read_bytes(), original)

    def test_emits_one_adapter_and_preserves_native_step_options(self):
        native_step = {
            "label": "Native task",
            "parallelism": 2,
            "soft_fail": [{"exit_status": 3}],
            "retry": {"automatic": [{"exit_status": -1, "limit": 3}]},
        }
        task = {
            "platform": "debian11", "bazel": "8.x", "shards": 2,
            "working_directory": ".", "environment": {"FLAG": "enabled"},
            "test_targets": ["//...", "-//:requires_docker"],
        }
        self.write_config({
            "bcr_test_module": {"module_path": "e2e/smoke", "tasks": {"example": task}},
        })
        upstream = SimpleNamespace(
            load_config=lambda _, path: yaml.safe_load(Path(path).read_text()),
            PLATFORMS={"debian11": {"docker-image": "test-image"}},
            runner_step=lambda **_: native_step.copy(),
            DEFAULT_PLATFORM="debian11",
        )

        def print_project(*_):
            steps = [upstream.runner_step(platform="debian11", task="example")]
            upstream.print_pipeline_steps(steps)

        upstream.print_project_pipeline = print_project
        output = io.StringIO()
        with chdir(self.checkout), redirect_stdout(output):
            adapter.generate(upstream)
        pipeline = json.loads(output.getvalue())
        step, = pipeline["steps"]
        self.assertIn("BCR_ADAPTER", pipeline["env"])
        self.assertNotIn("BCR_ADAPTER", step["env"])
        self.assertEqual(step["parallelism"], 2)
        self.assertEqual(step["soft_fail"], native_step["soft_fail"])
        self.assertEqual(step["retry"], native_step["retry"])
        self.assertEqual(step["agents"], {"queue": "linux-small"})
        job = json.loads(zlib.decompress(base64.b64decode(step["env"]["BCR_JOB"])))
        self.assertEqual(job["config"]["tasks"]["example"], task)
        self.assertEqual(job["module"], "e2e/smoke")


class DownloadTest(unittest.TestCase):
    @patch("bcr_pipeline.requests.Session")
    def test_checksum_is_verified_before_returning_bytes(self, create_session):
        response = create_session.return_value.__enter__.return_value.get.return_value
        response.content = b"expected data"
        url = "https://example.org/binary"
        checksum = hashlib.sha256(response.content).hexdigest()
        self.assertEqual(adapter.download(url, checksum), response.content)
        with self.assertRaisesRegex(ValueError, "SHA-256 mismatch"):
            adapter.download(url, "0" * 64)

    def test_hosted_commands_verify_uv_before_using_it(self):
        windows = adapter.hosted_command("windows", False)
        script = base64.b64decode(windows.split()[-1]).decode("utf-16-le")
        self.assertLess(script.index("Get-FileHash"), script.index("Expand-Archive"))
        linux = adapter.hosted_command("debian11", False)
        self.assertLess(linux.index("sha256sum -c"), linux.index("tar -xzf"))
        macos = adapter.hosted_command("macos", True)
        self.assertLess(macos.index("shasum -a 256 -c"), macos.index("tar -xzf"))


class MacJDKTest(unittest.TestCase):
    @patch("bcr_pipeline.download")
    def test_selects_java_home_from_verified_archive(self, download):
        content = io.BytesIO()
        with tarfile.open(fileobj=content, mode="w:gz") as archive:
            for binary in ("java", "javac"):
                info = tarfile.TarInfo(f"jdk/Contents/Home/bin/{binary}")
                info.mode = 0o755
                data = b"test executable"
                info.size = len(data)
                archive.addfile(info, io.BytesIO(data))
        download.return_value = content.getvalue()
        with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ):
            scratch = Path(directory)
            adapter.install_macos_jdk(scratch, "17")
            self.assertEqual(os.environ["JAVA_HOME"], str(scratch / "jdk/Contents/Home"))
        download.assert_called_once_with(adapter.JDK17_MAC_ARM, adapter.JDK17_MAC_ARM_SHA256)


class WindowsCheckoutTest(unittest.TestCase):
    def test_restores_lf_and_honors_explicit_crlf_attributes(self):
        with tempfile.TemporaryDirectory() as directory, chdir(directory):
            subprocess.run(["git", "init", "-q"], check=True)
            Path(".gitattributes").write_bytes(b"*.cmd text eol=crlf\n")
            Path("BUILD.bazel").write_bytes(b"# generated\n")
            Path("test.cmd").write_bytes(b"echo test\n")
            subprocess.run(["git", "-c", "core.autocrlf=false", "add", "."], check=True, capture_output=True)
            Path("BUILD.bazel").unlink()
            Path("test.cmd").unlink()
            subprocess.run([
                "git", "-c", "core.autocrlf=true", "checkout-index", "--force", "--all",
            ], check=True, capture_output=True)
            self.assertEqual(Path("BUILD.bazel").read_bytes(), b"# generated\r\n")
            adapter.normalize_windows_checkout()
            self.assertEqual(Path("BUILD.bazel").read_bytes(), b"# generated\n")
            self.assertEqual(Path("test.cmd").read_bytes(), b"echo test\r\n")


if __name__ == "__main__":
    unittest.main()

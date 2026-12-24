"""Run pinned BazelCI project tasks on bazel-contrib hosted queues."""

import base64
import json
import os
from pathlib import Path
import platform as host_platform
import re
import shlex
import subprocess
import sys
import tempfile
import types
import zlib

import requests
import yaml


UPSTREAM = "https://raw.githubusercontent.com/bazelbuild/continuous-integration/c075f51e04c1055940a3b07ac6db25a38af9da27/buildkite"
BAZELISK = "https://github.com/bazelbuild/bazelisk/releases/download/v1.31.0"
UV = "https://github.com/astral-sh/uv/releases/download/0.10.0"
DOCKER = "docker#v5.15.0"
JOB_ENV = [
    "BCR_ADAPTER", "BCR_JOB", "BUILDKITE_BRANCH", "BUILDKITE_COMMIT",
    "BUILDKITE_BUILD_NUMBER", "BUILDKITE_BUILD_URL", "BUILDKITE_JOB_ID",
    "BUILDKITE_LABEL", "BUILDKITE_ORGANIZATION_SLUG",
    "BUILDKITE_PIPELINE_DEFAULT_BRANCH", "BUILDKITE_PIPELINE_SLUG",
    "BUILDKITE_PARALLEL_JOB", "BUILDKITE_PARALLEL_JOB_COUNT",
]
ENTRY = (
    "import base64,os,zlib; "
    "exec(compile(zlib.decompress(base64.b64decode(os.environ['BCR_ADAPTER'])),"
    "'<hosted BazelCI adapter>','exec'))"
)
UV_RUN = [
    "run", "--no-project", "--python", "3.12",
    "--with", "PyYAML==6.0.5", "--with", "requests==2.34.2",
    "python", "-c", ENTRY, "worker",
]


def compress(data):
    return base64.b64encode(zlib.compress(data)).decode("ascii")


def download(url):
    response = requests.get(url, timeout=90)
    response.raise_for_status()
    return response.content


def load_bazelci():
    source = download(f"{UPSTREAM}/bazelci.py").decode()
    # Bazel's organization tables have no entry for hosted projects. Leave the
    # actual organization in place and default those services to unconfigured.
    original = "CLOUD_PROJECT = CLOUD_PROJECTS_PER_ORG[BUILDKITE_ORG]"
    if source.count(original) != 1:
        raise RuntimeError("Recheck the BazelCI organization adapter for this revision")
    source = source.replace(original, "CLOUD_PROJECT = CLOUD_PROJECTS_PER_ORG.get(BUILDKITE_ORG)")
    for name, fallback in {"LOG_BUCKET": '""', "RETRY_LOGS_BUCKET": '""', "DOWNSTREAM_PROJECTS": "{}"}.items():
        pattern = rf"(?ms)^({name} = \{{.*?^\}})\[BUILDKITE_ORG\]"
        source, matches = re.subn(pattern, rf"\1.get(BUILDKITE_ORG, {fallback})", source)
        if matches != 1:
            raise RuntimeError(f"Recheck the upstream {name} organization adapter")
    upstream = types.ModuleType("bazelci")
    sys.modules["bazelci"] = upstream
    exec(compile(source, f"{UPSTREAM}/bazelci.py", "exec"), upstream.__dict__)
    upstream.KZIPS_BUCKET_MAPPING.setdefault(upstream.BUILDKITE_ORG, "")
    upstream.SCRIPT_URL = f"{UPSTREAM}/bazelci.py"
    upstream.METRICS_SCRIPT_URL = f"{UPSTREAM}/collect_metrics.py"
    return upstream


def within_checkout(path, checkout):
    if not path.resolve().is_relative_to(checkout):
        raise ValueError(f"{path} escapes the build checkout")
    return path.resolve()


def windows_shell(lines):
    encoded = base64.b64encode("\n".join(lines).encode("utf-16-le")).decode()
    return "powershell.exe -NoProfile -NonInteractive -EncodedCommand " + encoded


def ps_quote(value):
    return "'" + value.replace("'", "''") + "'"


def hosted_command(platform, arm64):
    if platform == "windows":
        url = f"{UV}/uv-x86_64-pc-windows-msvc.zip"
        arguments = ", ".join(map(ps_quote, UV_RUN))
        return windows_shell([
            "$ErrorActionPreference = 'Stop'",
            "$ProgressPreference = 'SilentlyContinue'",
            "$scratch = Join-Path $env:TEMP ([guid]::NewGuid().ToString())",
            "New-Item -ItemType Directory -Path $scratch | Out-Null",
            "try {",
            f"  Invoke-WebRequest -UseBasicParsing '{url}' -OutFile (Join-Path $scratch 'uv.zip')",
            "  Expand-Archive (Join-Path $scratch 'uv.zip') $scratch",
            "  $uv = Get-ChildItem -Path $scratch -Filter uv.exe -Recurse | Select-Object -First 1",
            f"  $uvArgs = @({arguments})",
            "  & $uv.FullName @uvArgs",
            "  $result = $LASTEXITCODE",
            "} finally { Remove-Item -Recurse -Force $scratch }",
            "exit $result",
        ])

    arch = "aarch64" if arm64 else "x86_64"
    os_name = "apple-darwin" if platform.startswith("macos") else "unknown-linux-gnu"
    return "\n".join([
        "set -euo pipefail",
        'scratch="$(mktemp -d)"',
        """trap 'rm -rf "$scratch"' EXIT""",
        f'curl -fsSL --retry 3 {UV}/uv-{arch}-{os_name}.tar.gz -o "$scratch/uv.tar.gz"',
        'tar -xzf "$scratch/uv.tar.gz" --strip-components=1 -C "$scratch"',
        '"$scratch/uv" ' + shlex.join(UV_RUN),
    ])


def docker_step(label, image, *, commands=None, additional_env_vars=None,
                queue="default", enable_soft_fail=False, skip_checkout=False):
    options = {
        "image": image,
        "environment": [f"{key}={value}" for key, value in (additional_env_vars or {}).items()],
    }
    step = {
        "label": label,
        "agents": {"queue": "linux-small"},
        "checkout": {"skip": skip_checkout},
        "plugins": [{DOCKER: options}],
    }
    if commands:
        options.update(command=["/bin/bash", "-e", "-c", "\n".join(commands)],
                       **{"mount-buildkite-agent": True})
    if enable_soft_fail:
        step["soft_fail"] = True
    return step


def wrap_job(step, upstream, platform, job, runner):
    image = upstream.PLATFORMS[platform].get("docker-image")
    arm64 = platform.startswith("macos") or "arm64" in platform
    command = hosted_command(platform, arm64)
    if image:
        step["agents"] = {"queue": "linux-arm64-small" if arm64 else "linux-small"}
        step.pop("command", None)
        step["plugins"] = [{DOCKER: {
            "image": image,
            "command": ["/bin/bash", "-c", command],
            "environment": JOB_ENV,
            "mount-buildkite-agent": True,
        }}]
    else:
        queues = {"macos": "macos-medium", "macos_arm64": "macos-medium", "windows": "windows-medium"}
        if platform not in queues:
            raise ValueError(f"No compatible hosted queue for BazelCI platform {platform}")
        step["agents"] = {"queue": queues[platform]}
        step["command"] = command
    step.setdefault("env", {}).update(BCR_ADAPTER=runner, BCR_JOB=compress(json.dumps(job).encode()))
    return step


def generate(upstream):
    checkout = Path.cwd().resolve()
    presubmit = checkout / ".bcr/presubmit.yml"
    config = yaml.safe_load(presubmit.read_text())
    module = config.pop("bcr_test_module")
    # Anonymous-module and registry-only fields require the BCR service.
    project_fields = {"buildifier", "check_docs", "validate_config", "bazel"}
    if config.keys() - project_fields:
        raise ValueError(f"Registry-only presubmit fields: {sorted(config.keys() - project_fields)}")
    module_path = within_checkout(checkout / module.pop("module_path"), checkout)
    if not (module_path / "MODULE.bazel").is_file():
        raise ValueError(f"{module_path} does not contain MODULE.bazel")
    with tempfile.NamedTemporaryFile("w", dir=presubmit.parent, suffix=".yml") as handle:
        yaml.safe_dump(config | module, handle)
        handle.flush()
        loaded = upstream.load_config(None, handle.name)

    adapter = compress(Path(__file__).read_bytes())
    original_runner = upstream.runner_step

    def runner_step(*, platform, task, **kwargs):
        fields = loaded["tasks"][task]
        if fields.get("index_upload_gcs"):
            raise ValueError("index_upload_gcs requires Bazel's GCS infrastructure")
        within_checkout(module_path / fields.get("working_directory", "."), checkout)
        step = original_runner(platform=platform, task=task, **kwargs)
        version = fields.get("bazel") or loaded.get("bazel")
        if version:
            step["label"] += f" (Bazel {version})"
        payload = {"task": task, "module": str(module_path.relative_to(checkout)),
                   "config": {"bazel": loaded.get("bazel"), "tasks": {task: fields}}}
        return wrap_job(step, upstream, platform, payload, adapter)

    def validate_steps(commit):
        steps = upstream_validations(commit)
        for step in steps:
            args = step["plugins"][0][DOCKER]["command"][-1]
            file_config = next(arg for arg in shlex.split(args.splitlines()[-1]) if arg.startswith("--file_config="))
            wrap_job(step, upstream, upstream.DEFAULT_PLATFORM,
                     {"validate": file_config.split("=", 1)[1]}, adapter)
        return steps

    upstream_validations = upstream.create_config_validation_steps
    upstream.create_config_validation_steps = validate_steps
    upstream.create_docker_step = docker_step
    upstream.runner_step = runner_step
    # Hosted pipeline triggers and permissions already govern branch admission.
    # Bazel's internal PR and emergency services are unavailable here.
    upstream.create_initial_steps = lambda: []
    upstream.print_pipeline_steps = lambda steps, **_: print(json.dumps({"steps": steps}))
    upstream.print_project_pipeline(loaded, None, None, None, None)


def select_xcode(upstream, task):
    requested = upstream.get_requested_xcode_version(task)
    if not requested:
        return
    requested = upstream.XCODE_VERSION_OVERRIDES.get(requested, requested)
    for app in sorted(Path("/Applications").glob("Xcode*.app")):
        directory = app / "Contents/Developer"
        env = os.environ | {"DEVELOPER_DIR": str(directory)}
        result = subprocess.run(["xcrun", "xcodebuild", "-version"], env=env,
                                capture_output=True, text=True, check=False)
        version = result.stdout.splitlines()[:1]
        if version and (version[0] == f"Xcode {requested}" or version[0].startswith(f"Xcode {requested}.")):
            os.environ["DEVELOPER_DIR"] = str(directory)
            return
    raise ValueError(f"Xcode {requested} is unavailable on the hosted image")


def install_bazelisk(scratch, upstream):
    machine = host_platform.machine().lower()
    arch = "arm64" if machine in {"arm64", "aarch64"} else "amd64"
    os_name = {"Darwin": "darwin", "Linux": "linux", "Windows": "windows"}[host_platform.system()]
    suffix = ".exe" if os_name == "windows" else ""
    bazel = scratch / f"bazel{suffix}"
    bazel.write_bytes(download(f"{BAZELISK}/bazelisk-{os_name}-{arch}{suffix}"))
    bazel.chmod(0o755)
    os.environ["PATH"] = str(scratch) + os.pathsep + os.environ["PATH"]
    if os_name == "darwin":
        # Bazel's macOS fleet prefers IPv6. The hosted Mac queue may have no
        # route to the registry over IPv6, so let Java pick the address family.
        startup_flags = upstream.common_startup_flags
        build_flags = upstream.common_build_flags
        upstream.common_startup_flags = lambda: [
            flag for flag in startup_flags()
            if flag != "--host_jvm_args=-Djava.net.preferIPv6Addresses=true"
        ]
        upstream.common_build_flags = lambda bep, platform: [
            flag for flag in build_flags(bep, platform)
            if flag != "--jvmopt=-Djava.net.preferIPv6Addresses"
        ]
    if os_name == "windows":
        os.environ.setdefault("BAZEL_SH", str(Path(os.environ["ProgramFiles"]) / "Git/bin/bash.exe"))
        startup_flags = upstream.common_startup_flags
        upstream.common_startup_flags = lambda: [*startup_flags(), "--windows_enable_symlinks"]
        build_flags = upstream.common_build_flags
        upstream.common_build_flags = lambda bep, platform: [*build_flags(bep, platform), "--enable_runfiles"]


def run(upstream):
    job = json.loads(zlib.decompress(base64.b64decode(os.environ.pop("BCR_JOB"))))
    os.environ.pop("BCR_ADAPTER", None)
    checkout = Path.cwd().resolve()
    if "validate" in job:
        upstream.load_config(None, str(within_checkout(checkout / job["validate"], checkout)))
        return 0

    # Use hosted artifacts, but skip Bazel's private cloud defaults and retry logs.
    upstream.remote_caching_flags = lambda *args, **kwargs: []
    upstream.log_retry = lambda: None
    upstream.activate_xcode = lambda task: select_xcode(upstream, task)
    # BazelCI prints every environment variable; user-defined values can be secrets.
    upstream.print_environment_variables_info = lambda: None
    config = job["config"]
    if not config["bazel"]:
        config.pop("bazel")
    with tempfile.TemporaryDirectory(prefix="bcr-") as path:
        scratch = Path(path)
        install_bazelisk(scratch, upstream)
        file_config = scratch / "presubmit.yml"
        file_config.write_text(yaml.safe_dump(config), encoding="utf-8")
        module = within_checkout(checkout / job["module"], checkout)
        return upstream.main(["runner", f"--file_config={file_config}",
                              f"--repo_location={module}", f"--task={job['task']}"])


if __name__ == "__main__":
    if sys.argv[1] == "generate":
        generate(load_bazelci())
    else:
        sys.exit(run(load_bazelci()))

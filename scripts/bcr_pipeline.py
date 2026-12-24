"""Run pinned BazelCI project tasks on bazel-contrib hosted queues."""

import base64
from contextlib import contextmanager, nullcontext
from hashlib import sha256
import json
import os
from pathlib import Path
import platform as host_platform
import re
import shlex
import subprocess
import sys
import tarfile
import tempfile
import types
import zlib

import requests
from requests.adapters import HTTPAdapter
from urllib3.util import Retry
import yaml


UPSTREAM_REVISION = "c075f51e04c1055940a3b07ac6db25a38af9da27"
UPSTREAM = f"https://raw.githubusercontent.com/bazelbuild/continuous-integration/{UPSTREAM_REVISION}/buildkite"
UPSTREAM_SHA256 = "76ad289ef20ee635231f04f62f53d7f2825dbbf7c6bf9c1da8388acd3c680c68"
BAZELISK = "https://github.com/bazelbuild/bazelisk/releases/download/v1.31.0"
UV = "https://github.com/astral-sh/uv/releases/download/0.10.0"
# GitHub's release asset digests for the versions above.
BAZELISK_SHA256 = {
    "bazelisk-darwin-arm64": "c3e737c6728970d967a9b0a06d1314fe1b829224f13ffc2360b9b97dae8db0d8",
    "bazelisk-linux-amd64": "37c6c243a5a0d2cb6a16a74012c108c47ae9eb5c0455251881e66e7f393a4ce1",
    "bazelisk-linux-arm64": "202bd85dfd6b427187ffa0cf4892dbae7796ddd37a66f69c75519260492c4aaf",
    "bazelisk-windows-amd64.exe": "19ec714cfaae7bffbf9379c4f19cf7f7b22fce7f2573950f6815cb0da977e398",
}
UV_SHA256 = {
    "uv-aarch64-apple-darwin.tar.gz": "82d4b99dc6ea686695b5ee142ceba03dd3e3eda2b414e94215ab7bce94972fbb",
    "uv-aarch64-unknown-linux-gnu.tar.gz": "c300afd5f2d31df039fe6a26a2d68a76b62832098c272a43e1e74ab9efd4fbd7",
    "uv-x86_64-pc-windows-msvc.zip": "4037b444541f695cd2eb93188a9346de3e334af562381411deade0a31c7bf898",
    "uv-x86_64-unknown-linux-gnu.tar.gz": "230e328948c92dd1ebad83949c4d56e83813dfe9c6362a4c519e6a227973f1ae",
}
JDK17_MAC_ARM = (
    "https://github.com/adoptium/temurin17-binaries/releases/download/"
    "jdk-17.0.21.1%2B2/OpenJDK17U-jdk_aarch64_mac_hotspot_17.0.21.1_2.tar.gz"
)
JDK17_MAC_ARM_SHA256 = "2a88ccb044a8fb00957be93245da6357c11b55717511509d147cbcc5d93b2109"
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


def download(url, expected_sha256):
    retries = Retry(total=3, backoff_factor=1, status_forcelist=(429, 500, 502, 503, 504))
    with requests.Session() as session:
        session.mount("https://", HTTPAdapter(max_retries=retries))
        response = session.get(url, timeout=(10, 90))
        response.raise_for_status()
        content = response.content
    if sha256(content).hexdigest() != expected_sha256:
        raise ValueError(f"SHA-256 mismatch for {url}")
    return content


def load_bazelci():
    source = download(f"{UPSTREAM}/bazelci.py", UPSTREAM_SHA256).decode("utf-8")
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
    # Local Kythe archives can go to Buildkite. GCS uploads are rejected during generation.
    upstream.KZIPS_BUCKET_MAPPING.setdefault(upstream.BUILDKITE_ORG, "")
    # Upstream helpers normally download from master even when the entry script is pinned.
    upstream.SCRIPT_URL = f"{UPSTREAM}/bazelci.py"
    upstream.METRICS_SCRIPT_URL = f"{UPSTREAM}/collect_metrics.py"
    return upstream


def within_checkout(path, checkout):
    resolved = path.resolve()
    if not resolved.is_relative_to(checkout):
        raise ValueError(f"{path} escapes the build checkout")
    return resolved


def workspace_path(base, value, checkout):
    if not isinstance(value, str) or Path(value).is_absolute():
        raise ValueError(f"Expected a checkout-relative workspace directory, got {value!r}")
    path = within_checkout(base / value, checkout)
    if not path.is_dir():
        raise ValueError(f"Workspace directory does not exist: {path}")
    return path


def windows_shell(lines):
    encoded = base64.b64encode("\n".join(lines).encode("utf-16-le")).decode()
    return "powershell.exe -NoProfile -NonInteractive -EncodedCommand " + encoded


def ps_quote(value):
    return "'" + value.replace("'", "''") + "'"


def hosted_command(platform, arm64):
    # Upstream workers already have Python, Bazelisk, and their dependencies.
    # Hosted workers bootstrap a pinned uv and Python on each platform.
    if platform == "windows":
        asset = "uv-x86_64-pc-windows-msvc.zip"
        checksum = UV_SHA256[asset]
        arguments = ", ".join(map(ps_quote, UV_RUN))
        return windows_shell([
            "$ErrorActionPreference = 'Stop'",
            "$ProgressPreference = 'SilentlyContinue'",
            "$scratch = Join-Path $env:TEMP ([guid]::NewGuid().ToString())",
            "New-Item -ItemType Directory -Path $scratch | Out-Null",
            "try {",
            "  $archive = Join-Path $scratch 'uv.zip'",
            f"  Invoke-WebRequest -UseBasicParsing '{UV}/{asset}' -OutFile $archive",
            f"  if ((Get-FileHash -Algorithm SHA256 $archive).Hash -ne '{checksum}') {{ throw 'uv checksum mismatch' }}",
            "  Expand-Archive $archive $scratch",
            "  $uv = Get-ChildItem -Path $scratch -Filter uv.exe -Recurse | Select-Object -First 1",
            f"  $uvArgs = @({arguments})",
            "  & $uv.FullName @uvArgs",
            "  $result = $LASTEXITCODE",
            "} finally { Remove-Item -Recurse -Force $scratch }",
            "exit $result",
        ])

    arch = "aarch64" if arm64 else "x86_64"
    macos = platform.startswith("macos")
    os_name = "apple-darwin" if macos else "unknown-linux-gnu"
    asset = f"uv-{arch}-{os_name}.tar.gz"
    checksum_command = "shasum -a 256 -c" if macos else "sha256sum -c"
    return "\n".join([
        "set -euo pipefail",
        'scratch="$(mktemp -d)"',
        """trap 'rm -rf "$scratch"' EXIT""",
        f'curl -fsSL --retry 3 --max-time 180 {UV}/{asset} -o "$scratch/uv.tar.gz"',
        f'printf "%s  %s\\n" {UV_SHA256[asset]} "$scratch/uv.tar.gz" | {checksum_command}',
        'tar -xzf "$scratch/uv.tar.gz" --strip-components=1 -C "$scratch"',
        '"$scratch/uv" ' + shlex.join(UV_RUN),
    ])


def docker_step(label, image, *, commands=None, additional_env_vars=None,
                queue="default", enable_soft_fail=False, skip_checkout=False):
    # Upstream mounts its host SDKs and git mirrors into privileged containers.
    # Hosted utilities use the supplied image and only mount the agent if needed.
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


def wrap_job(step, upstream, platform, job):
    # Preserve the upstream step's retries, priority, sharding and soft failure.
    # Swap its worker launch command for the hosted queue and runtime adapter.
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
    step.setdefault("env", {})["BCR_JOB"] = compress(json.dumps(job).encode("utf-8"))
    return step


def load_project(upstream, checkout, project_config=None):
    presubmit = within_checkout(checkout / (project_config or ".bcr/presubmit.yml"), checkout)
    config = yaml.safe_load(presubmit.read_text(encoding="utf-8"))
    if project_config:
        # Native BazelCI projects run from the repository root and keep their
        # own Bazel configuration. BazelCI owns the legacy platforms schema.
        if not isinstance(config, dict):
            raise ValueError(f"{project_config} must contain a BazelCI mapping")
        for name in config.get("imports", []):
            within_checkout(presubmit.parent / name, checkout)
        return checkout, upstream.load_config(None, str(presubmit))
    if not isinstance(config, dict) or not isinstance(config.get("bcr_test_module"), dict):
        raise ValueError(".bcr/presubmit.yml must contain a bcr_test_module mapping")
    module = config.pop("bcr_test_module")
    # The BCR driver can also construct an anonymous consumer. We run the
    # repository's test module directly and accept project-level BazelCI controls.
    project_fields = {"buildifier", "check_docs", "validate_config", "bazel"}
    if config.keys() - project_fields:
        raise ValueError(f"Registry-only presubmit fields: {sorted(config.keys() - project_fields)}")
    module_path = workspace_path(checkout, module.pop("module_path", None), checkout)
    if not (module_path / "MODULE.bazel").is_file():
        raise ValueError(f"{module_path} does not contain MODULE.bazel")
    # Keep the normalized file beside the original so upstream finds its imports.
    for name in module.get("imports", []):
        within_checkout(presubmit.parent / name, checkout)
    with tempfile.NamedTemporaryFile("w", dir=presubmit.parent, suffix=".yml", encoding="utf-8") as handle:
        yaml.safe_dump(config | module, handle)
        handle.flush()
        return module_path, upstream.load_config(None, handle.name)


def generate(upstream, project_config=None):
    checkout = Path.cwd().resolve()
    module_path, loaded = load_project(upstream, checkout, project_config)
    adapter = compress(Path(__file__).read_bytes())
    original_runner = upstream.runner_step

    def runner_step(*, platform, task, **kwargs):
        fields = loaded["tasks"][task]
        if fields.get("index_upload_gcs"):
            raise ValueError("index_upload_gcs requires Bazel's GCS infrastructure")
        workspace_path(module_path, fields.get("working_directory", "."), checkout)
        step = original_runner(platform=platform, task=task, **kwargs)
        version = fields.get("bazel") or loaded.get("bazel")
        if version:
            step["label"] += f" (Bazel {version})"
        # Ship the already-expanded task from this checkout. Each host runs the
        # same configuration without rereading a moving branch or reinterpreting fields.
        payload = {
            "task": task,
            "module": str(module_path.relative_to(checkout)),
            "config": {"bazel": loaded.get("bazel"), "tasks": {task: fields}},
        }
        if project_config:
            payload["enable_bzlmod"] = False
        if platform.startswith("macos") and os.getenv("BCR_MACOS_JDK"):
            payload["macos_jdk"] = os.environ["BCR_MACOS_JDK"]
        return wrap_job(step, upstream, platform, payload)

    def validate_steps(commit):
        # Upstream validation fetches a fresh bazelci.py. Use our pinned loader
        # on hosted workers, while retaining its changed-BazelCI-file selection.
        return [
            wrap_job({"label": f":cop: Validate {path}"}, upstream, upstream.DEFAULT_PLATFORM, {"validate": path})
            for path in upstream.get_modified_files(commit)
            if path.startswith(".bazelci/") and Path(path).suffix in upstream.CONFIG_FILE_EXTENSIONS
        ]

    upstream.create_config_validation_steps = validate_steps
    upstream.create_docker_step = docker_step
    upstream.runner_step = runner_step
    # Hosted pipeline triggers and permissions already govern branch admission.
    # Bazel's internal PR and emergency services are unavailable here.
    upstream.create_initial_steps = lambda: []
    # A single upload shares the adapter source across every worker. Individual
    # jobs carry only their own task payload.
    upstream.print_pipeline_steps = lambda steps, **_: print(json.dumps({
        "env": {"BCR_ADAPTER": adapter}, "steps": steps,
    }))
    upstream.print_project_pipeline(loaded, None, None, None, None)


def select_xcode(upstream, task):
    # Use the hosted image's default unless requested. Set DEVELOPER_DIR for
    # this job instead of running upstream's sudo xcode-select globally.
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


def normalize_windows_checkout():
    # BCR starts from a source archive, while hosted Git for Windows may
    # materialize CRLF. Restore only files Git converted from LF without an
    # explicit CRLF attribute. Checkout-index temp files avoid the stat cache
    # skipping files that are clean under the current autocrlf setting.
    paths = []
    records = subprocess.check_output(["git", "ls-files", "--eol", "-z"])
    for record in records.split(b"\0"):
        eol, _, path = record.partition(b"\t")
        if eol.startswith(b"i/lf") and b"w/crlf" in eol and b"eol=crlf" not in eol:
            paths.append(path)
    if not paths:
        return

    checkouts = subprocess.check_output(
        [
            "git", "-c", "core.autocrlf=false", "-c", "core.eol=lf",
            "checkout-index", "--temp", "--stdin", "-z",
        ],
        input=b"\0".join(paths) + b"\0",
    )
    for record in checkouts.rstrip(b"\0").split(b"\0"):
        temporary, path = record.split(b"\t", 1)
        Path(os.fsdecode(temporary)).replace(os.fsdecode(path))


def install_bazelisk(scratch, upstream):
    machine = host_platform.machine().lower()
    arch = "arm64" if machine in {"arm64", "aarch64"} else "amd64"
    os_name = {"Darwin": "darwin", "Linux": "linux", "Windows": "windows"}[host_platform.system()]
    suffix = ".exe" if os_name == "windows" else ""
    asset = f"bazelisk-{os_name}-{arch}{suffix}"
    bazel = scratch / f"bazel{suffix}"
    bazel.write_bytes(download(f"{BAZELISK}/{asset}", BAZELISK_SHA256[asset]))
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
        normalize_windows_checkout()
        # Hosted Git for Windows supplies Bash. Native file symlinks and
        # runfiles match the checkout-based smoke tests on the other hosts.
        os.environ.setdefault("BAZEL_SH", str(Path(os.environ["ProgramFiles"]) / "Git/bin/bash.exe"))
        startup_flags = upstream.common_startup_flags
        upstream.common_startup_flags = lambda: [*startup_flags(), "--windows_enable_symlinks"]
        build_flags = upstream.common_build_flags
        upstream.common_build_flags = lambda bep, platform: [*build_flags(bep, platform), "--enable_runfiles"]


def install_macos_jdk(scratch, version):
    # Upstream macOS machines already have a system JDK. Hosted images do
    # not guarantee one, so provision the selected toolchain inside this job.
    if version != "17":
        raise ValueError(f"No pinned macOS JDK distribution for Java {version}")
    archive = scratch / "jdk.tar.gz"
    archive.write_bytes(download(JDK17_MAC_ARM, JDK17_MAC_ARM_SHA256))
    with tarfile.open(archive) as tar:
        tar.extractall(scratch, filter="data")
    java_homes = [
        path for path in scratch.glob("*/Contents/Home")
        if (path / "bin/java").is_file() and (path / "bin/javac").is_file()
    ]
    if len(java_homes) != 1:
        raise ValueError("Pinned macOS JDK archive does not contain one Java home")
    java_home = java_homes[0]
    os.environ["JAVA_HOME"] = str(java_home)
    os.environ["PATH"] = str(java_home / "bin") + os.pathsep + os.environ["PATH"]


@contextmanager
def enable_bzlmod(workspace, checkout):
    # The BCR driver appends this setting to the test module's .bazelrc.
    # Apply it in the actual task workspace so nested modules and shell
    # commands also get Bzlmod on Bazel 6. The hosted checkout is disposable.
    bazelrc = within_checkout(workspace / ".bazelrc", checkout)
    original = bazelrc.read_bytes() if bazelrc.exists() else None
    bazelrc.write_bytes((original or b"") + b"\ncommon --enable_bzlmod\n")
    try:
        yield
    finally:
        if original is None:
            bazelrc.unlink(missing_ok=True)
        else:
            bazelrc.write_bytes(original)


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
        if "macos_jdk" in job:
            install_macos_jdk(scratch, job["macos_jdk"])
        file_config = scratch / "presubmit.yml"
        file_config.write_text(yaml.safe_dump(config), encoding="utf-8")
        module = workspace_path(checkout, job["module"], checkout)
        task = config["tasks"][job["task"]]
        workspace = workspace_path(module, task.get("working_directory", "."), checkout)
        bzlmod = enable_bzlmod(workspace, checkout) if job.get("enable_bzlmod", True) else nullcontext()
        with bzlmod:
            return upstream.main([
                "runner", f"--file_config={file_config}", f"--repo_location={module}",
                f"--task={job['task']}",
            ])


def main():
    try:
        if sys.argv[1] == "generate":
            generate(load_bazelci(), *sys.argv[2:])
            return 0
        if sys.argv[1] == "worker":
            return run(load_bazelci())
        raise ValueError(f"Unknown adapter command: {sys.argv[1]}")
    except (IndexError, OSError, ValueError, requests.RequestException, yaml.YAMLError) as error:
        print(f"BazelCI adapter: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())

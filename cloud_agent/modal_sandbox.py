"""The real Sandbox: an isolated machine on Modal."""
import posixpath
import tarfile
import tempfile

import modal

ROOT = "/workspace/repo"
COMMAND_TIMEOUT = 120
# billed on the larger of this request and actual use
CPU_CORES = 1
MEMORY_MIB = 2048
# shortcut: Modal enforces these hard stops, saving work before them is ticket 07
MAX_SECONDS = 90 * 60
IDLE_SECONDS = 30 * 60
# output goes to a file, not a pipe, so a background process cannot stall the command
_RUN = 'out=$(mktemp); timeout -s KILL "$2" bash -c "$1" >"$out" 2>&1 </dev/null; code=$?; cat "$out"; exit $code'


class ModalSandbox:
    def __enter__(self):
        app = modal.App.lookup("cloud-agent", create_if_missing=True)
        # the official Node image already has Python 3 and git
        image = modal.Image.from_registry("node:22-bookworm").apt_install("python3-pip", "python3-venv")
        self._sandbox = modal.Sandbox.create(
            app=app, image=image, cpu=CPU_CORES, memory=MEMORY_MIB,
            timeout=MAX_SECONDS, idle_timeout=IDLE_SECONDS)
        return self

    def __exit__(self, *exc):
        self._sandbox.terminate()

    def upload(self, source):
        with tempfile.NamedTemporaryFile(suffix=".tar") as archive:
            with tarfile.open(archive.name, "w") as tar:
                tar.add(source, arcname=".")
            self._sandbox.filesystem.copy_from_local(archive.name, "/tmp/repo.tar")
        self._check(f"mkdir -p {ROOT} && tar -xf /tmp/repo.tar -C {ROOT} --no-same-owner "
                    f"&& chown -R $(id -u):$(id -g) {ROOT} && rm /tmp/repo.tar", workdir="/")

    def read_file(self, path):
        return self._sandbox.filesystem.read_bytes(posixpath.join(ROOT, path)).decode()

    def write_file(self, path, content):
        target = posixpath.join(ROOT, path)
        self._sandbox.filesystem.make_directory(posixpath.dirname(target))
        self._sandbox.filesystem.write_bytes(content.encode(), target)

    def run(self, command, timeout=COMMAND_TIMEOUT, workdir=ROOT):
        process = self._sandbox.exec(
            "bash", "-c", _RUN, "bash", command, str(timeout), workdir=workdir, text=False)
        output = process.stdout.read()
        code = process.wait()
        if code == 137:
            output += f"\nkilled (time limit {timeout} seconds, or out of memory)".encode()
        return code, output.decode("utf-8", "surrogateescape")

    def _check(self, command, **options):
        code, output = self.run(command, **options)
        if code:
            raise RuntimeError(f"preparing the Sandbox failed: {output.strip()}")

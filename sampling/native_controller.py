"""Build and drive a native C99 current controller in its own process."""

from contextlib import ExitStack
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import threading
import time

from . import controller_c99 as c99

ASSETS = c99.ASSETS.parent / "controller_sil"
HIDDEN = getattr(subprocess, "CREATE_NO_WINDOW", 0)
REAL_FIELDS = ("adc_lsb_v", "zero_v", "gain_v_a", "bus_v", "kp", "copper_ohm", "l_times_fs")


def digest(data):
    return hashlib.sha256(data).hexdigest()


def kernel_digest():
    return digest(
        b"\0".join(
            p.read_bytes()
            for p in (c99.ASSETS / "pcs_current.h", c99.ASSETS / "pcs_current.c", ASSETS / "host.c")
        )
    )


def _compiler(selected):
    requested = selected or os.environ.get("CC")
    options = (str(requested),) if requested else ("gcc", "clang")
    for candidate in options:
        path = shutil.which(candidate)
        if path:
            return Path(path).resolve()
    if not requested and os.name == "nt":
        for key in sorted(os.environ, reverse=True):
            if key.startswith("ANSYSEM_ROOT") and key.removeprefix("ANSYSEM_ROOT").isdigit():
                common = Path(os.environ[key]) / "common"
                for path in sorted(common.glob("MinGW-*/bin/gcc.exe"), reverse=True):
                    if path.is_file():
                        return path.resolve()
    raise ValueError("编译 C 源码需要 GCC 或 Clang。可在「源码」菜单选择编译器，或设置 CC 为编译器路径。")


def _compile(folder, output, bits, source=None, header=None, compiler=None):
    cc = _compiler(compiler)
    shutil.copyfile(c99.ASSETS / "pcs_current.h", folder / "pcs_current.h")
    shutil.copyfile(ASSETS / "host.c", folder / "host.c")
    body = (c99.ASSETS / "pcs_current.c").read_bytes() if source is None else source
    (folder / "controller.c").write_bytes(body)
    flags = ["-DPCS_LIVE_CONTROLLER"] if source is None else []
    if source is not None:
        (folder / "pcs_settings.h").write_bytes(header)
    if bits == 32:
        flags.append("-DPCS_REAL32")
    if os.name == "nt" and "clang" not in cc.name.lower():
        flags.extend(("-static", "-Wl,--no-insert-timestamp"))
    env = {**os.environ, "PATH": str(cc.parent) + os.pathsep + os.environ.get("PATH", "")}
    command = [
        str(cc),
        "-std=c99",
        "-O2",
        "-ffp-contract=off",
        *flags,
        "controller.c",
        "host.c",
        "-lm",
        "-o",
        "controller.exe" if os.name == "nt" else "controller",
    ]
    try:
        run = subprocess.run(
            command, cwd=folder, env=env, capture_output=True, timeout=30, creationflags=HIDDEN
        )
    except subprocess.TimeoutExpired as exc:
        raise ValueError("C 编译超过 30 秒。") from exc
    if run.returncode:
        msg = (run.stderr or run.stdout).decode("utf-8", errors="replace").strip()
        raise ValueError(f"C 编译失败（{run.returncode}）\n{msg[-2600:]}")
    shutil.copy2(folder / command[-1], output)
    try:
        version = subprocess.run(
            [str(cc), "-dumpversion"],
            cwd=folder,
            env=env,
            capture_output=True,
            timeout=5,
            creationflags=HIDDEN,
        )
    except (OSError, subprocess.TimeoutExpired):
        return cc.name
    return (cc.name + " " + version.stdout.decode(errors="replace").strip()).strip()


def _name(bits):
    return f"pcs_sil{bits}" + (".exe" if os.name == "nt" else "")


PLANT_HOST = "pcs_prototype" + (".exe" if os.name == "nt" else "")
PLANT_FILES = ("prototype.c", "pcs_sequence.h", "virtual_mcu.h", "dsp_io.h", "dsp_model.h", "pwm_plant.h",
               "network_mna.c", "network_bridge.h")


def plant_digest(source=None):
    return digest(b"\0".join(source if name=="pcs_sequence.h" and source is not None else
                             (ASSETS / name).read_bytes() for name in PLANT_FILES))


def build_plant(output, source=None, compiler=None):
    cc = _compiler(compiler)
    flags = ["-static", "-Wl,--no-insert-timestamp"] if os.name == "nt" and "clang" not in cc.name.lower() else []
    with tempfile.TemporaryDirectory(prefix="pcs-plant-") as tmp:
        for name in PLANT_FILES:
            shutil.copyfile(ASSETS / name, Path(tmp) / name)
        if source is not None:
            (Path(tmp) / "pcs_sequence.h").write_bytes(source)
        env = {**os.environ, "PATH": str(cc.parent) + os.pathsep + os.environ.get("PATH", "")}
        result = subprocess.run(
            [str(cc), "-std=c99", "-O2", "-ffp-contract=off", *flags, "prototype.c", "-lm", "-o", PLANT_HOST],
            cwd=tmp, env=env, timeout=30, capture_output=True, creationflags=HIDDEN,
        )
        if result.returncode:
            raise ValueError("虚拟样机编译失败。"+result.stderr.decode(errors="replace")[-1400:])
        shutil.copy2(Path(tmp) / PLANT_HOST, output)


def plant_host():
    for folder in (ASSETS / "runtime", c99.ASSETS.parents[2] / ".build/controller-sil"):
        exe, meta = folder / PLANT_HOST, folder / "hosts.json"
        if exe.is_file() and meta.is_file():
            record = json.loads(meta.read_bytes())
            if record.get("plant_sha256") == plant_digest() and record["binaries"].get(PLANT_HOST) == digest(exe.read_bytes()):
                return exe
    return None


NETWORK_HOST = "pcs_network" + (".exe" if os.name == "nt" else "")


def network_digest(source=None):
    controller = (ASSETS / "network_control.h").read_bytes() if source is None else source
    return digest((ASSETS / "network_mna.c").read_bytes() + b"\0" + controller)


def network_host():
    for folder in (ASSETS / "runtime", c99.ASSETS.parents[2] / ".build/controller-sil"):
        exe, meta = folder / NETWORK_HOST, folder / "hosts.json"
        if exe.is_file() and meta.is_file():
            record = json.loads(meta.read_bytes())
            if (record.get("network_sha256") == network_digest()
                    and record["binaries"].get(NETWORK_HOST) == digest(exe.read_bytes())):
                return exe
    return None


def build_network(output, source=None, compiler=None):
    cc = _compiler(compiler)
    flags = ["-static", "-Wl,--no-insert-timestamp"] if os.name == "nt" and "clang" not in cc.name.lower() else []
    with tempfile.TemporaryDirectory(prefix="pcs-net-") as tmp:
        shutil.copyfile(ASSETS / "network_mna.c", Path(tmp) / "network_mna.c")
        header = (ASSETS / "network_control.h").read_bytes() if source is None else source
        (Path(tmp) / "network_control.h").write_bytes(header)
        env = {**os.environ, "PATH": str(cc.parent) + os.pathsep + os.environ.get("PATH", "")}
        result = subprocess.run(
            [str(cc), "-std=c99", "-O2", "-ffp-contract=off", *flags, "network_mna.c", "-lm", "-o", NETWORK_HOST],
            cwd=tmp, env=env, timeout=30, capture_output=True, creationflags=HIDDEN,
        )
        if result.returncode:
            raise ValueError("通用网络求解器编译失败。" + result.stderr.decode(errors="replace")[-1400:])
        shutil.copy2(Path(tmp) / NETWORK_HOST, output)


def build_hosts(directory):
    directory.mkdir(parents=True, exist_ok=True)
    manifest = {"kernel_sha256": kernel_digest(), "binaries": {}}
    for bits in (32, 64):
        output = directory / _name(bits)
        with tempfile.TemporaryDirectory(prefix="pcs-build-") as tmp:
            compiler_name = _compile(Path(tmp), output, bits)
        manifest["binaries"][output.name] = digest(output.read_bytes())
    build_plant(directory / PLANT_HOST)
    manifest["plant_sha256"] = plant_digest()
    manifest["binaries"][PLANT_HOST] = digest((directory / PLANT_HOST).read_bytes())
    build_network(directory / NETWORK_HOST)
    manifest["network_sha256"] = network_digest()
    manifest["binaries"][NETWORK_HOST] = digest((directory / NETWORK_HOST).read_bytes())
    manifest["compiler"] = compiler_name
    (directory / "hosts.json").write_text(json.dumps(manifest, indent=2), encoding="ascii")


def _prebuilt(bits):
    for folder in (ASSETS / "runtime", c99.ASSETS.parents[2] / ".build/controller-sil"):
        meta, path = folder / "hosts.json", folder / _name(bits)
        if meta.is_file() and path.is_file():
            try:
                record = json.loads(meta.read_text(encoding="ascii"))
                if record["kernel_sha256"] == kernel_digest() and record["binaries"].get(
                    path.name
                ) == digest(path.read_bytes()):
                    return path, record["compiler"]
            except (ValueError, KeyError, TypeError, AttributeError):
                continue
    return None


class NativeController:
    def __init__(self, bits, source, compiler, cancel):
        self.bits, self.source, self.compiler, self.cancel = bits, source, compiler, cancel
        self.stack = ExitStack()
        self.done = threading.Event()
        self.proc = None
        self.calls = 0
        self.identity = {}
        self.abort_reason = ""

    def start(self, algorithm, sections, unsafe32, params):
        if self.bits == 32 and unsafe32:
            raise ValueError(f"{unsafe32} 次准 PR 支路单精度极点已到单位圆，请调带宽或选双精度。")
        folder = Path(self.stack.enter_context(tempfile.TemporaryDirectory(prefix="pcs-sil-")))
        builtin = _prebuilt(self.bits) if self.source is None else None
        body = (c99.ASSETS / "pcs_current.c" if self.source is None else self.source).read_bytes()
        header = c99.settings_header(algorithm, sections, unsafe32, params)
        if builtin:
            exe, compiler_name = builtin
        else:
            exe = folder / _name(self.bits)
            compiler_name = _compile(
                folder, exe, self.bits, None if self.source is None else body, header, self.compiler
            )
        self.identity = {
            "source": self.source.name if self.source else "内置 pcs_current.c",
            "settings_algorithm": algorithm,
            "precision_bits": self.bits,
            "compiler": compiler_name,
            "source_sha256": digest(body),
            "settings_sha256": digest(header),
            "executable_sha256": digest(exe.read_bytes()),
            "abi": "pcs_current_step / 1",
        }
        if self.cancel.is_set():
            raise ValueError("仿真已停止。")
        self.log = self.stack.enter_context(tempfile.TemporaryFile())
        self.proc = subprocess.Popen(
            [str(exe)],
            cwd=folder,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=self.log,
            creationflags=HIDDEN,
        )
        self.watchdog = threading.Thread(target=self._watch, daemon=True)
        self.watchdog.start()
        fields = [
            c99.MODES[algorithm],
            len(sections),
            params["adc_max_code"],
            params["pwm_counts"],
            params["compare_limit"],
            *(params[k] for k in REAL_FIELDS),
        ]
        fields.extend(s[k] for s in sections for k in ("b0", "a1", "a2"))
        if self.exchange(fields) != f"PCS-SIL/1 {self.bits}".encode("ascii"):
            raise ValueError("C 进程未返回预期的浮点精度与协议。")

    def _watch(self):
        deadline = time.monotonic() + 150
        while not self.done.wait(0.1):
            if self.cancel.is_set() or time.monotonic() >= deadline:
                self.abort_reason = "仿真已停止。" if self.cancel.is_set() else "C 闭环超过 150 秒。"
                self.proc.kill()
                return

    def exchange(self, fields):
        wire = " ".join(format(v, ".17g") for v in fields).encode("ascii") + b"\n"
        try:
            self.proc.stdin.write(wire)
            self.proc.stdin.flush()
            response = self.proc.stdout.readline(96)
            if response.endswith(b"\n"):
                return response.strip()
        except (OSError, ValueError):
            pass
        self.log.seek(0)
        detail = self.log.read(1600).decode(errors="replace").strip()
        raise ValueError(
            self.abort_reason or f"C 控制器中止或返回无效数据（中断 {self.calls + 1}）。{detail}"
        )

    def step(self, code, reference, next_reference, grid):
        answer = self.exchange((code, reference, next_reference, grid))
        try:
            value = int(answer)
        except ValueError:
            raise ValueError("C 控制器返回了无效的比较计数。诊断信息请写到 stderr。") from None
        if not -(2**31) <= value < 2**31:
            raise ValueError("C 控制器比较计数超出 int32_t。")
        self.calls += 1
        return value

    def close(self):
        self.done.set()
        if self.proc is not None:
            self.watchdog.join()
            try:
                self.proc.stdin.close()
            except OSError:
                pass
            try:
                self.proc.wait(timeout=1)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                self.proc.wait()
            self.proc.stdout.close()
        self.stack.close()


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser()
    parser.add_argument("--build-hosts", required=True, type=Path)
    build_hosts(parser.parse_args().build_hosts)

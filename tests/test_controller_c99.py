import csv
import hashlib
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
from zipfile import ZipFile

from sampling import controller_c99, digital_control as dc, project

ROOT = Path(__file__).resolve().parents[1]
DEMO = ROOT / "示例" / "数字闭环控制" / "HERIC_6kW_同步电流环.json"
CC = os.environ.get("CC") or shutil.which("gcc") or shutil.which("clang")


def build(folder, *flags, main="replay.c"):
    target = folder / ("probe.exe" if os.name == "nt" else "probe")
    subprocess.run([CC, "-std=c99", "-pedantic", "-Wall", "-Wextra", "-Werror", "-O2",
                    "-ffp-contract=off", *flags, "pcs_current.c", main, "-lm", "-o", str(target)],
                   cwd=folder, check=True, capture_output=True)
    return target


class ControllerPackage(unittest.TestCase):
    def test_vectors_capture_only_executed_interrupts_and_archive_reopens(self):
        data = project.read(DEMO)
        run = dc.simulate(data, {"extra_us": 51}, capture_vectors=True)
        accepted = [e for e in run["events"] if e.compare is not None]
        self.assertGreater(run["metrics"]["dropped"], 0)
        self.assertEqual(len(accepted), len(run["replay"]["vectors"]))
        self.assertNotIn("replay", dc.simulate(data))
        with tempfile.TemporaryDirectory() as temp:
            folder = Path(temp)
            path = folder / "电流环.zip"
            controller_c99.write_bundle(path, data, run)
            original = path.read_bytes()
            with ZipFile(path) as bundle:
                manifest = json.loads(bundle.read("manifest.json"))
                for name, digest in manifest["sha256"].items():
                    self.assertEqual(hashlib.sha256(bundle.read(name)).hexdigest(), digest)
                vector = list(csv.DictReader(io.StringIO(bundle.read("vectors.csv").decode("ascii"))))
                self.assertEqual([int(row["expected_compare"]) for row in vector], [e.compare for e in accepted])
                self.assertEqual([int(row["load_ps"]) for row in vector], [e.load or -1 for e in accepted])
                saved = bundle.extract("project.json", folder)
                self.assertEqual(dc.simulate(project.read(saved))["metrics"], run["metrics"])
            controller_c99.write_bundle(path, data, run)
            self.assertEqual(path.read_bytes(), original)
            with patch("sampling.controller_c99.os.replace", side_effect=OSError("locked")), self.assertRaises(OSError):
                controller_c99.write_bundle(path, data, run)
            self.assertEqual(path.read_bytes(), original)
            self.assertFalse(list(folder.glob(".pcs-c99-*")))

    def test_cli_can_export_both_and_preserves_earlier_package_on_invalid_input(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            output, package = folder / "sil.json", folder / "controller.zip"
            args = [sys.executable, str(ROOT / "sampling_app.py"), "--simulate-controller", str(DEMO),
                    "--controller-c99", str(package), "--controller-output", str(output)]
            subprocess.run(args, check=True)
            result = json.loads(output.read_bytes())
            self.assertNotIn("replay", result)
            with ZipFile(package) as bundle:
                self.assertEqual(json.loads(bundle.read("manifest.json"))["metrics"], result["metrics"])
            original = package.read_bytes()
            bad = folder / "wrong.json"
            project.write(bad, project.fresh("dc_three"))
            args[3] = str(bad)
            self.assertEqual(subprocess.run(args, capture_output=True).returncode, 2)
            self.assertEqual(package.read_bytes(), original)
            self.assertEqual(json.loads(output.read_bytes())["status"], "error")
            args[3] = str(DEMO)
            args[-1] = str(package)
            self.assertEqual(subprocess.run(args, capture_output=True).returncode, 2)
            self.assertEqual(package.read_bytes(), original)

    @unittest.skipUnless(CC, "C99 compiler required")
    def test_compiled_replay_for_three_algorithms_both_power_directions(self):
        for algorithm, power, extra in (("pr", 6000, 0), ("p", -3000, 51), ("deadbeat", -1000, 0), ("multi_pr",6000,0)):
            with self.subTest(algorithm=algorithm), tempfile.TemporaryDirectory() as tmp:
                folder = Path(tmp)
                data = project.read(DEMO)
                data["power"][data["topology"]]["power_w"] = power
                cfg = {"algorithm": algorithm, "extra_us": extra, "pwm_counts": 1599, "limit_pct": 80}
                if algorithm == "multi_pr":
                    cfg.update(grid_h5_pct=4,pr_branches={"3":{"ratio":2},"7":{"ratio":3,"width_hz":4}})
                run = dc.simulate(data, cfg, capture_vectors=True)
                controller_c99.write_bundle(folder / "test.zip", data, run)
                with ZipFile(folder / "test.zip") as bundle:
                    bundle.extractall(folder)
                exe = build(folder)
                args = [str(exe), "vectors.csv"]
                output = subprocess.run(args, cwd=folder, check=True, capture_output=True)
                stats = json.loads(output.stdout)
                self.assertEqual((stats["rows"], stats["max_error_counts"]), (len(run["replay"]["vectors"]), 0))
                if algorithm == "pr":
                    v = folder / "vectors.csv"
                    lines = v.read_text().splitlines()
                    first = lines[1].split(",")
                    first[5] = str(int(first[5]) - 2)
                    lines[1] = ",".join(first)
                    v.write_text("\n".join(lines) + "\n")
                    drift = subprocess.run(args, cwd=folder, capture_output=True)
                    self.assertEqual((drift.returncode, json.loads(drift.stdout)["max_error_counts"]), (1, 2))
                    subprocess.run([*args, "2"], cwd=folder, check=True, capture_output=True)
                    v.write_text("\n".join(lines[:-1]) + "\n")
                    self.assertEqual(subprocess.run(args, cwd=folder, capture_output=True).returncode, 2)

    @unittest.skipUnless(CC, "C99 compiler required")
    def test_compiled_binary32_quantization_and_exact_half_counts(self):
        data = project.read(DEMO)
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            def extract(cfg):
                controller_c99.write_bundle(folder / "test.zip", data, dc.simulate(data, cfg, capture_vectors=True))
                with ZipFile(folder / "test.zip") as bundle:
                    bundle.extractall(folder)
            extract({})
            exe = build(folder, "-DPCS_REAL32")
            probe = subprocess.run([str(exe), "vectors.csv", "1"], cwd=folder, check=True, capture_output=True)
            stats = json.loads(probe.stdout)
            self.assertEqual(stats["rows"], 2880)
            self.assertLessEqual(stats["max_error_counts"], 1)
            data["power"][data["topology"]]["bus_v"] = 400.
            extract({"algorithm": "p", "pwm_counts": 2, "limit_pct": 100})
            (folder / "rounding.c").write_text("""
#include "pcs_current.h"
int main(void) {
    pcs_current_state state;
    int32_t out;
    pcs_current_reset(&state);
    const int voltages[] = {100,300,-100,-300,1000,-1000};
    const int expected[] = {0,2,0,-2,2,-2};
    for (int i = 0; i < 6; ++i) {
        if (!pcs_current_step(&state,2048,0,0,voltages[i],&out) || out != expected[i]) return 1;
    }
    return pcs_current_step(&state,4096,0,0,0,&out) || out != 0;
}
""", encoding="ascii")
            exe = build(folder, main="rounding.c")
            subprocess.run([str(exe)], cwd=folder, check=True)
